"""Live copy of NOCA's task records, read straight from the sandbox's task database.

One long-running, read-only process in the sandbox sends each new record as a JSON line. Asking the
`noca` command instead takes seconds per question.
"""
import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from noca_ui.settings import STORE

RETRY_SECONDS = 5
RESULT_CHARS = 1500
ARTIFACT = re.compile(r"/app/\.noca_runs/workspace/[A-Za-z0-9_.-]+/artifacts/[A-Za-z0-9_-]+\.png")
PART_KINDS = {"thinking": "thinking", "text": "says", "tool-call": "action"}
ORDER_HINT = "When you call propose_plan, write each step's fields in this exact order: id, description, profile."
ENDED = {"succeeded", "failed", "stopped"}

READER = r"""
import json, sqlite3, sys, time
seq, old, beat, seen = int(sys.argv[1]), None, 0, None
def send(**line): print(json.dumps(line), flush=True)
while True:  # The database is made by the first task, so a new sandbox has none.
    try:
        db = sqlite3.connect("file:/app/.noca_runs/tasks.sqlite3?mode=ro", uri=True)
        db.execute("select 1 from requests"); break
    except sqlite3.OperationalError: send(type="beat"); time.sleep(1)
while True:
    if time.time() - beat > 10: beat = time.time(); send(type="beat")
    now = db.execute("pragma data_version").fetchone()
    if now == seen: time.sleep(0.3); continue
    rows = db.execute("select seq, task_id, kind, payload from events where seq > ? order by seq limit 200", (seq,)).fetchall()
    for seq, task, kind, payload in rows:
        data = json.loads(payload)
        if kind == "progress" or kind == "audit" and data.get("event") != "model_request":
            send(type="event", seq=seq, task=task, kind=kind, data=data)
        if kind == "response_recorded" or kind == "request_queued" and data.get("kind") == "replan":
            row = db.execute("select payload, response from requests where task_id = ? and id = ?", (task, data["request_id"])).fetchone()
            if row: send(type="event", seq=seq, task=task, kind="person", data={**json.loads(row[0]), **json.loads(row[1] or "{}")})
    if len(rows) == 200: continue
    tasks = db.execute("select id, query, status, used_requests, final from tasks order by rowid").fetchall()
    asks = db.execute("select task_id, id, payload from requests where status = 'pending' and kind = 'input'").fetchall()
    if (tasks, asks) != old:
        old = (tasks, asks); send(type="tasks", tasks=tasks, asks=asks)
    seen = now  # Read before the rows, so a later change is never missed.
"""


def openshell(*command: str) -> list[str]:
    """Command that runs something in NOCA's sandbox, with the OpenShell that NOCA installed."""
    found = sorted(Path.home().glob(".noca/openshell/v*/*/openshell"), key=lambda p: p.stat().st_mtime)
    if not found:
        raise RuntimeError("NOCA's OpenShell was not found. Run `noca gateway start` first.")
    return [str(found[-1]), "sandbox", "exec", "--no-tty", "-n", STORE.now.sandbox, "--", *command]


def pretty(value: object) -> str:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return value
    return json.dumps(value, indent=1, ensure_ascii=False)


def parsed(args: object) -> dict:
    """Tool arguments arrive as a dict or as JSON text."""
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return {}
    return {k: v for k, v in args.items() if v is not None} if isinstance(args, dict) else {}


def elements_of(result: object) -> dict[int, str]:
    """Numbered page elements and their text, from the result of reading a page."""
    state = result.get("result") if isinstance(result, dict) else None
    text = state.get("interactive_elements") if isinstance(state, dict) else None
    found: dict[int, str] = {}
    for part in re.split(r"(?m)^\s*(?:\|[^|]*\|)?(?=\[\d+\]<)", text or ""):
        match = re.match(r"\[(\d+)\]<(.*?)/?>(.*)", part, re.S)
        if match:
            named = re.search(r"(?:aria-label|placeholder|title)=([^=]*?)(?= [\w-]+=|$)", match[2].strip())
            words = " ".join(re.sub(r"<!--.*?-->", "", match[3]).split())
            found[int(match[1])] = (words or (named[1].strip() if named else ""))[:80]
    return found


def entries_of(kind: str, data: dict) -> list[dict]:
    """What a person wants to read from one raw record."""
    name = data.get("event")
    base = {"time": data.get("timestamp"), "phase": data.get("phase")}
    if kind == "person":
        words = data.get("answer") or data.get("message")
        if words:
            return [{**base, "kind": "you", "text": words.split("\n" + ORDER_HINT)[0]}]
        return [{**base, "kind": "note", "text": "You denied this."}] if data.get("decision") == "deny" else []
    if kind != "audit":
        return []
    if name == "model_response":
        out = []
        for part in data["response"]["parts"]:
            part_kind = PART_KINDS.get(part["part_kind"])
            if part_kind == "action":
                out.append({**base, "kind": "action", "tool": part["tool_name"], "args": parsed(part["args"])})
            elif part_kind and part.get("content"):
                out.append({**base, "kind": part_kind, "text": part["content"]})
        return out
    if name == "tool_finished":
        shots = [a for a in data.get("artifacts") or [] if ARTIFACT.fullmatch(a)]
        return [{**base, "kind": "result", "tool": data.get("tool"), "shots": shots,
                 "text": pretty(data.get("result"))[:RESULT_CHARS]}]
    if data.get("error"):
        return [{**base, "kind": "error", "name": name, "text": data["error"]}]
    return []


class Records:
    """Thread-safe store. `version` grows with every change; readers wait on `changed`."""

    def __init__(self) -> None:
        self.changed = threading.Condition()
        self.version = 0
        self.connected = False
        self.tasks: tuple[dict, ...] = ()
        self.entries: dict[str, tuple[dict, ...]] = {}
        self.last_tool: dict = {}
        self.page: dict = {"seq": 0, "elements": {}}  # The page the model read last.
        self.heard: dict[str, float] = {}  # When each task last did something.
        self._seq = 0
        self._process: subprocess.Popen | None = None

    def apply(self, line: dict) -> None:
        with self.changed:
            self.connected = True
            if line["type"] == "tasks":
                asks = {task: {**json.loads(payload), "request_id": rid} for task, rid, payload in line["asks"]}
                self.tasks = tuple({"id": i, "query": q, "status": s, "calls": n, "ask": asks.get(i),
                                    "final": (json.loads(f) or {}).get("conclusion") if f else None}
                                   for i, q, s, n, f in line["tasks"])
            elif line["type"] == "event":
                task, self._seq = line["task"], line["seq"]
                self.heard = {**self.heard, task: time.time()}
                data = line["data"]
                if data.get("event") == "tool_finished" and data.get("tool") == "browser":
                    elements = elements_of(data.get("result"))
                    if elements:
                        self.page = {"seq": line["seq"], "elements": elements}
                fresh = tuple({**e, "seq": line["seq"], "label": self._label(e)} for e in entries_of(line["kind"], data))
                self.entries = {**self.entries, task: self.entries.get(task, ()) + fresh}
                if data.get("event") in ("tool_finished", "tool_error"):
                    self.last_tool = {"seq": line["seq"], "tool": data.get("tool"), "at": time.time()}
            self._bump()

    def _label(self, entry: dict) -> str:
        return self.page["elements"].get((entry.get("args") or {}).get("index"), "")

    def task(self, task_id: str) -> dict | None:
        return next((t for t in self.tasks if t["id"] == task_id), None)

    def poke(self) -> None:
        """Show a change that is not in NOCA's own records."""
        with self.changed:
            self._bump()

    def _bump(self) -> None:
        self.version += 1
        self.changed.notify_all()

    def follow(self) -> None:
        """Run forever, reconnecting if the sandbox restarts."""
        while True:
            try:
                self._read()
            except (RuntimeError, OSError) as error:
                print(f"records: {error}", file=sys.stderr, flush=True)
            with self.changed:
                self.connected = False
                self._bump()
            time.sleep(RETRY_SECONDS)

    def _read(self) -> None:
        sandbox = STORE.now.sandbox
        with subprocess.Popen(openshell("python3", "-u", "-c", READER, str(self._seq)),
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE) as process:
            self._process = process
            for line in process.stdout:
                if STORE.now.sandbox != sandbox:
                    return process.kill()
                try:
                    self.apply(json.loads(line))
                except (ValueError, KeyError, TypeError) as error:
                    print(f"records: {error!r}", file=sys.stderr, flush=True)

    def restart(self) -> None:
        """Read another sandbox from its beginning."""
        with self.changed:
            self.tasks, self.entries, self.last_tool, self._seq = (), {}, {}, 0
            self.page = {"seq": 0, "elements": {}}
            self.connected = False
            self._bump()
        if self._process:
            self._process.kill()
