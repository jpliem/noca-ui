"""The connection to the VM: live mouse and target box, and the finished files."""
import json
import re
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path

from noca_ui.settings import STORE

SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "ServerAliveInterval=15", "-o", "StrictHostKeyChecking=yes"]
OFFICE = {".docx", ".doc", ".odt", ".pptx", ".ppt", ".odp", ".xlsx", ".xls", ".ods", ".csv", ".rtf"}
RETRY_SECONDS = 5
FADE_SECONDS = 2.0
MAX_FILE = 200 << 20

LIST = r"""
import json, os, sys
root = sys.argv[1]; out = []
for folder, _, names in os.walk(root):
    for name in names:
        path = os.path.join(folder, name)
        if name.startswith((".", "~$")) or os.path.islink(path): continue
        info = os.stat(path); out.append({"name": os.path.relpath(path, root), "size": info.st_size, "time": info.st_mtime})
print(json.dumps(sorted(out, key=lambda f: -f["time"])[:100]))
"""


def target_of(tool: str, args: dict) -> dict | None:
    """Where an action will land: a page element to look up, or a point or area given by the model."""
    if tool == "browser" and args.get("index") is not None:
        return {"index": args["index"], "target_id": args.get("target_id")}
    if tool != "computer_action":
        return None
    for action in args.get("actions") or []:
        target = action.get("target") or {}
        for shape in ("region", "point"):
            # The VM's screenshots have the desktop's own size, so capture_px equals desktop pixels.
            if shape in target:
                return {shape: target[shape]}
    return None


class VmLink:
    def __init__(self) -> None:
        self.changed = threading.Condition()
        self.version = 0
        self.state = {"connected": False, "mouse": None, "box": None, "marks": [], "screen": [1920, 1080]}
        self._process: subprocess.Popen | None = None
        self._target: dict | None = None
        self._clear: threading.Timer | None = None

    def aim(self, target: dict | None) -> None:
        """Show where the next action lands; None removes it after a moment so it can be seen."""
        with self.changed:
            if self._clear:
                self._clear.cancel()
                self._clear = None
            if target is None:
                if self._target is not None:
                    self._clear = threading.Timer(FADE_SECONDS, self._drop)
                    self._clear.daemon = True
                    self._clear.start()
                return
            if target == self._target:
                return
            self._target = target
        if "index" in target:
            self._send({"op": "track", **target})
        else:
            self._send({"op": "track"})
            spot = target.get("region") or {**target["point"], "width": 0, "height": 0}
            self._set(box={**spot, "inside": True, "label": ""})

    def ask_marks(self, indexes: list[int]) -> None:
        self._send({"op": "marks", "indexes": indexes})

    def _drop(self) -> None:
        with self.changed:
            self._target = None
        self._send({"op": "track"})
        self._set(box=None, marks=[])

    def _send(self, command: dict) -> None:
        process = self._process
        if not process:
            return
        try:
            process.stdin.write(json.dumps(command).encode() + b"\n")
            process.stdin.flush()
        except (BrokenPipeError, ValueError):
            pass  # follow() is already reconnecting.

    def restart(self) -> None:
        """Connect again, to the VM that is in the settings now."""
        if self._process:
            self._process.kill()

    def _set(self, **change: object) -> None:
        with self.changed:
            if all(self.state.get(k) == v for k, v in change.items()):
                return
            self.state = {**self.state, **change}
            self.version += 1
            self.changed.notify_all()

    def apply(self, line: dict) -> None:
        if line["type"] == "mouse":
            self._set(connected=True, mouse={"x": line["x"], "y": line["y"]}, screen=line["screen"])
        elif line["type"] == "marks":
            self._set(marks=line["marks"])
        elif line["type"] == "box" and self._target and "index" in self._target:
            box = line["box"]
            # Keep the last place when the page has already moved on after a click.
            if box and box["index"] == self._target["index"]:
                self._set(box=box)

    def follow(self) -> None:
        source = (Path(__file__).parent / "vm_helper.py").read_text()
        while True:
            command = [*destination(), "exec python3 -u -c " + shlex.quote(source)]
            with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
                self._process = process
                if self._target and "index" in self._target:
                    self._send({"op": "track", **self._target})
                for line in process.stdout:
                    try:
                        self.apply(json.loads(line))
                    except (ValueError, KeyError, TypeError) as error:
                        print(f"vm: {error!r}", file=sys.stderr, flush=True)
                self._process = None
            self._set(connected=False)
            time.sleep(RETRY_SECONDS)


def destination() -> list[str]:
    return [*SSH, "--", STORE.now.vm_ssh]


def folder(thread: str) -> str:
    return f"{STORE.now.files_dir}/{thread}"


def ssh(command: str, timeout: int = 60) -> bytes:
    done = subprocess.run([*destination(), command], capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
    if done.returncode:
        raise RuntimeError(done.stderr.decode(errors="replace").strip()[-300:] or "the VM command failed")
    return done.stdout


def list_files(thread: str) -> list[dict]:
    return json.loads(ssh(f"python3 -c {shlex.quote(LIST)} {shlex.quote(folder(thread))}"))


def file_path(thread: str, name: str) -> str:
    if name.startswith("/") or re.search(r"(^|/)\.\.?(/|$)|[\x00-\x1f]", name):
        raise ValueError("bad file name")
    return f"{folder(thread)}/{name}"


def read_file(thread: str, name: str) -> bytes:
    path = shlex.quote(file_path(thread, name))
    # The file was made by the model, so a link must not lead out of the task folder.
    inside = f'case "$(realpath -e -- {path})" in {shlex.quote(folder(thread) + "/")}*) ;; *) echo "not in the task folder" >&2; exit 1;; esac'
    return ssh(f"{inside}; test $(stat -c %s -- {path}) -le {MAX_FILE} && cat -- {path}", timeout=300)


def preview_pdf(thread: str, name: str) -> bytes:
    """Word, PowerPoint and Excel files as PDF, converted in the VM and kept until the file changes."""
    path = shlex.quote(file_path(thread, name))
    return ssh(f"""set -e; src="$(realpath -e -- {path})"
case "$src" in {shlex.quote(folder(thread) + "/")}*) ;; *) echo "not in the task folder" >&2; exit 1;; esac
key="$(sha256sum < "$src" | cut -c1-64)"; out="$HOME/.cache/noca-previews/$key"
if [ ! -s "$out.pdf" ]; then
  mkdir -p "$out"
  timeout 100 soffice -env:UserInstallation=file://$HOME/.cache/noca-preview-profile --headless --convert-to pdf --outdir "$out" "$src" >/dev/null 2>&1 || true
  mv "$out"/*.pdf "$out.pdf" 2>/dev/null || {{ echo "could not make a preview" >&2; exit 1; }}
  rmdir "$out"
fi
cat "$out.pdf" """, timeout=120)
