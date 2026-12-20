"""Turns chat messages into NOCA tasks, and answers NOCA's approval questions."""
import re
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

from noca_ui.records import ENDED, ORDER_HINT, Records
from noca_ui.settings import MODES, STORE
from noca_ui.vmlink import folder

MARKER = "\n\n[Standing instructions]\n"
EARLIER = "\n\n[Earlier in this chat]\n"
SAVE = ("If the request asks for a file or document, save the finished file with terminal_use on the target in {folder} (create the folder first). "
        "python3 there has openpyxl, python-docx and python-pptx. Check the finished file before you finish. Do not save working files in that folder.\n")
LOOKING = {
    "browser": {"init", "state", "content", "scroll", "scroll_to_text", "dropdown_options", "download_status",
                "download_progress", "downloads"},
    "terminal": {"operation", "operations", "output", "state", "get_cwd", "exists", "is_directory", "read_file"},
}
LOOKING_TOOLS = {"computer", "accessibility", "wait", "transfer_status"}
COMMAND_SECONDS = 300
RESUME_SECONDS = 240
TOO_SLOW = "exit status 124"
TRIES = 3
CONTEXT_CHARS = 2500
STOP_SECONDS = 90  # After this, Stop can be pressed again.
RESENDS = 3
UNLIMITED = "started-without-asking"  # NOCA itself does not ask, so this cannot be tightened while the task runs.
RECOVERY = re.compile(r"Recovery required \((\w+)\)")
PLAIN = {
    "terminal_task": "This task has already ended. Send a new message to go on.",
    "control_pending": "The agent has not read your last message yet. Try again in a moment.",
    "invalid_control_state": "The agent is still making its plan. Try again when it starts working.",
    "unanswered_input": "Answer the agent's question first.",
    "stale_request": "The agent no longer waits for this answer.",
    "response_conflict": "This question was already answered.",
    "target_revalidation_failed": "NOCA cannot reach the VM. Check that it is running, then press Continue.",
    "operation_settlement_failed": "NOCA cannot reach the VM to check its last action. Check that it is running, then try again.",
    "configuration_changed": "NOCA's configuration changed, so this task cannot go on. Stop it and send the request again.",
    "missing_artifact": "Some of this task's records are gone, so it cannot go on. Stop it and send the request again.",
    "recovery_required": "This task cannot go on from here. Stop it and send the request again.",
    TOO_SLOW: "NOCA took too long to answer. Try again in a moment.",
}


def thread_of(task_id: str) -> str:
    return re.sub(r"\.\d+$", "", task_id)


def request_of(query: str) -> str:
    """The user's own words, without the parts this file adds."""
    return query.split(EARLIER)[0].split(MARKER)[0].replace("\n" + ORDER_HINT, "").strip()


def plain(error: Exception) -> str:
    """What a person can do about an error from NOCA."""
    return next((words for code, words in PLAIN.items() if code in str(error)), str(error))


def reason_of(ask: dict | None) -> str:
    """Why NOCA wants a person to check what happened, or "" for any other question."""
    found = RECOVERY.match((ask or {}).get("question") or "")
    return found[1] if found else ""


def calls_of(ask: dict | None) -> tuple[str, ...]:
    return tuple(str(c.get("call_id")) for c in (ask or {}).get("approvals") or [] if c.get("call_id"))


def only_looks(approval: dict) -> bool:
    tool = approval.get("tool")
    return tool in LOOKING_TOOLS or (approval.get("args") or {}).get("command") in LOOKING.get(tool, ())


def build_query(text: str, thread: str, earlier: dict | None) -> str:
    context = ""
    if earlier:
        result = earlier["final"] or f"It ended as: {earlier['status']}."
        context = (f"{EARLIER}This continues an earlier task. Its request was: {request_of(earlier['query'])[:CONTEXT_CHARS]}\n"
                   f"Its result was: {result[:CONTEXT_CHARS]}\nIts files are in {folder(thread)}.")
    return f"{text}{context}{MARKER}{SAVE.format(folder=folder(thread))}{STORE.now.rules}\n{ORDER_HINT}"


def noca(*args: str) -> None:
    done = subprocess.run(["noca", "task", args[0], STORE.now.sandbox, *args[1:]], capture_output=True, text=True,
                          timeout=COMMAND_SECONDS, stdin=subprocess.DEVNULL)
    if done.returncode:
        raise RuntimeError((done.stderr.strip() or done.stdout.strip())[-300:] or "noca failed")


def start(*args: str) -> None:
    """`noca task start`, again if its first check ran out of time. Nothing has started at that point."""
    for left in reversed(range(TRIES)):
        try:
            return noca("start", *args)
        except RuntimeError as error:
            if not str(error).rstrip(":").endswith(f"list: {TOO_SLOW}"):
                raise
            if not left:
                raise RuntimeError("This computer is too busy for NOCA right now. Try again in a moment.") from error


class Chat:
    def __init__(self, records: Records) -> None:
        self.records = records
        self._modes = STORE.permissions()
        self.cleared = STORE.cleared()
        self._working: dict[str, tuple[str, float]] = {}  # What this program is doing to a task, and until when at most.
        self._answers: dict[str, tuple[str, int]] = {}  # The last answer after an interruption, and how often it may be sent again.
        self._approved: dict[str, tuple[str, ...]] = {}
        self._answering = threading.Lock()
        self._starting = threading.Lock()

    def view(self, task: dict) -> dict:
        """What the page needs to know about a task besides NOCA's own record."""
        ask, mode = task["ask"], self._modes.get(task["id"], "all")
        kind, until = self._working.get(task["id"], ("", 0))
        return {"mode": "none" if mode == UNLIMITED else mode, "fixed": mode == UNLIMITED,
                "working": kind if time.time() < until and task["status"] not in ENDED else "",
                "reason": reason_of(ask), "again": bool(calls_of(ask)) and calls_of(ask) == self._approved.get(task["id"])}

    @contextmanager
    def _doing(self, task: str, kind: str, seconds: float = COMMAND_SECONDS) -> Iterator[None]:
        if self.view(self.records.task(task) or {"id": task, "ask": None, "status": ""})["working"] == "stopping":
            yield  # Stopping stays on screen.
            return
        self._mark(task, kind, seconds)
        try:
            yield
        finally:
            if self._working.get(task, ("",))[0] == kind:
                self._mark(task, "", 0)

    def _mark(self, task: str, kind: str, seconds: float) -> None:
        self._working = {**self._working, task: (kind, time.time() + seconds)}
        self.records.poke()

    def _set_mode(self, task: str, mode: str) -> None:
        known = {t["id"] for t in self.records.tasks} | {task}
        self._modes = {k: v for k, v in {**self._modes, task: mode}.items() if k in known}
        STORE.save_permissions(self._modes)
        self.records.poke()

    def set_mode(self, task: str, mode: str) -> None:
        """Change the permission of a task that has not ended."""
        if self._modes.get(task) == UNLIMITED:
            raise RuntimeError("This task started with “Never ask”. Stop it to choose another permission.")
        self._set_mode(task, mode)

    def clear(self, threads: set[str]) -> None:
        """Take chats off the list. Their files and NOCA's records stay, so this can be undone."""
        if any(thread_of(t["id"]) in threads and t["status"] not in ENDED for t in self.records.tasks):
            raise RuntimeError("This chat has not ended. Stop it first.")
        self._set_cleared(self.cleared | threads)

    def restore(self, threads: set[str] | None) -> None:
        """Put chats back on the list; None means all."""
        self._set_cleared(self.cleared - threads if threads is not None else frozenset())

    def _set_cleared(self, threads: frozenset[str]) -> None:
        STORE.save_cleared(threads)
        self.cleared = threads
        self.records.poke()

    def send(self, text: str, thread: str | None, mode: str) -> str:
        """Start a task, or correct the one that is running in this chat. Returns the task id."""
        with self._starting:
            parts = [t for t in self.records.tasks if thread and thread_of(t["id"]) == thread]
            if not self.records.connected or thread and not parts:
                raise RuntimeError("Still connecting to NOCA. Try again in a moment.")
            last = parts[-1] if parts else None
            if last and last["status"] not in ENDED:
                self._correct(last, text)
                return last["id"]
            busy = next((t for t in self.records.tasks if t["status"] not in ENDED), None)
            if busy:
                raise RuntimeError(f"NOCA does one task at a time, and “{request_of(busy['query'])[:60]}” has not ended. Open that chat to answer or stop it.")
            thread = thread or time.strftime("%y%m%d-%H%M%S")
            task = f"{thread}.{len(parts) + 1}" if last else thread
            extra = ["--approve-tools"] if mode == "none" else []
            self._set_mode(task, UNLIMITED if mode == "none" else mode)
            start("--task-id", task, "--query", build_query(text, thread, last), *extra)
            return task

    def _correct(self, task: dict, text: str) -> None:
        ask = task["ask"]
        if ask and not ask.get("approvals"):
            return self.answer(task["id"], ask["request_id"], None, text)  # It asked for words, so these are the answer.
        if task["status"] in ("planning", "pausing"):
            raise RuntimeError(PLAIN["invalid_control_state"])
        with self._doing(task["id"], "correcting"):
            noca("inject", "--task-id", task["id"], "--message", f"{text}\n{ORDER_HINT}")
            if task["status"] != "running":
                # Nothing is running, so nothing would read the message.
                with self._answering:
                    self._resume(task["id"])

    def answer(self, task: str, request: str, decision: str | None, message: str | None) -> None:
        if message:
            self._answers = {**self._answers, task: (message, RESENDS)}
        self._respond(task, request, decision, message)

    def _respond(self, task: str, request: str, decision: str | None, message: str | None) -> None:
        with self._answering, self._doing(task, "answering"):
            found = self.records.task(task)
            if not found or not found["ask"] or found["ask"]["request_id"] != request:
                raise RuntimeError("This question was already answered.")
            if decision == "approve":
                self._approved = {**self._approved, task: calls_of(found["ask"])}
            reply = ["--decision", decision] if decision else ["--message", message]
            noca("respond", "--task-id", task, "--request-id", request, *reply)
            self._resume(task)

    def stop(self, task: str) -> None:
        self._mark(task, "stopping", STOP_SECONDS)
        try:
            noca("stop", "--task-id", task)
        except (RuntimeError, subprocess.TimeoutExpired) as error:
            self._mark(task, "", 0)
            if "terminal_task" not in str(error):  # It ended by itself, which is what was asked for.
                raise

    def _resume(self, task: str) -> None:
        end = time.time() + RESUME_SECONDS
        while True:
            try:
                return start("--task-id", task)
            except RuntimeError as error:
                # The run that asked the question may need a moment to close.
                # It is safe to repeat: a task that is already running refuses a second run.
                if "terminal_task" in str(error):
                    return  # It ended in the meantime.
                waiting = "runner_active" in str(error) or TOO_SLOW in str(error)
                if not waiting or time.time() > end:
                    raise
                if self._moves(task):
                    return
                time.sleep(0.3)

    def _moves(self, task: str) -> bool:
        found = self.records.task(task)
        return bool(found) and (found["status"] in ENDED or bool(found["ask"]) or found["status"] == "running")

    def resume(self, task: str) -> None:
        """Continue a task that does not run: its answer was saved, or its run was cut off."""
        with self._answering, self._doing(task, "answering"):
            self._resume(task)

    def watch(self) -> None:
        """Run forever: answer what the person has already decided."""
        seen: set[str] = set()
        version = -1
        while True:
            with self.records.changed:
                self.records.changed.wait_for(lambda: self.records.version != version)
                version, tasks = self.records.version, self.records.tasks
            for task in tasks:
                if task["ask"] and task["status"] == "awaiting_input" and task["ask"]["request_id"] not in seen:
                    if self.care(task):
                        seen.add(task["ask"]["request_id"])

    def care(self, task: dict) -> bool:
        """Handle one question without a person, if allowed. False: look again when something changes."""
        ask, name, reason = task["ask"], task["id"], reason_of(task["ask"])
        if reason:
            if self._modes.get(name) in (UNLIMITED, "none"):
                self._set_mode(name, "careful")  # What happened is uncertain, so the old permission no longer holds.
            text, left = self._answers.get(name, ("", 0))
            if reason == "target_changed" and left:
                # Only the page or screen moved between question and answer. NOCA wants the same answer again.
                self._answers = {**self._answers, name: (text, left - 1)}
                self._quietly(name, ask, None, text)
            return True
        calls = ask.get("approvals") or []
        if not calls:
            return True
        self._answers = {k: v for k, v in self._answers.items() if k != name}
        mode = self._modes.get(name)
        if mode == "none" or mode == "careful" and all(map(only_looks, calls)):
            self._quietly(name, ask, "approve", None)
            return True
        return False  # The person may still choose another permission.

    def _quietly(self, task: str, ask: dict, decision: str | None, message: str | None) -> None:
        try:
            self._respond(task, ask["request_id"], decision, message)
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
            print(f"answer: {error}", file=sys.stderr, flush=True)  # The question stays on screen for a person.
