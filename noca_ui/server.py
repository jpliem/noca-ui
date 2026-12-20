"""The web server: chat with a NOCA agent and watch it use the VM's desktop, with its target and pointer drawn on it.

It also runs the model tap that NOCA's model calls pass through, so NOCA needs it running. See modeltap.py.
"""
import argparse
import base64
import hmac
import json
import os
import re
import subprocess
import sys
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from noca_ui import model, vmlink
from noca_ui.chat import Chat, plain, request_of, thread_of
from noca_ui.modeltap import LiveState, Target, tap_handler
from noca_ui.records import ARTIFACT, ENDED, Records, openshell
from noca_ui.settings import MODES, STORE, checked, origin

PORT = int(os.environ.get("NOCA_UI_PORT", 8765))
TAP_PORT = int(os.environ.get("NOCA_UI_TAP_PORT", 8766))
TICK = 0.1
PING_SECONDS = 10
QUIET_SECONDS = 300
MAX_BODY = 64 << 10
MAX_TEXT = 8000
COOKIE = "noca_ui"
TOKEN_FILE, TAP_TOKEN_FILE = "page.token", "tap.token"
VNC_PASSWORD_CHARS = 8
WEB = Path(__file__).parent / "web"
ORIGIN = f"http://127.0.0.1:{PORT}"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
PAGES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css"),
         "/settings": ("settings.html", "text/html"), "/settings.js": ("settings.js", "text/javascript")}
SHOWN = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
         ".webp": "image/webp", ".txt": "text/plain; charset=utf-8", ".md": "text/plain; charset=utf-8"}
LIVE = LiveState()
RECORDS = Records()
VM = vmlink.VmLink()
CHAT = Chat(RECORDS)
_shots: dict[str, bytes] = {}


# The sandboxed agent may reach this computer's ports, so the page needs a secret it does not have.
TOKEN = STORE.token(TOKEN_FILE)


def policy() -> str:
    # The desktop must be under another host name than this page, so that the VM never receives this page's cookie.
    return (f"default-src 'self'; img-src 'self' data:; frame-src 'self' {STORE.now.desktop_url}; object-src 'none'; "
            "base-uri 'none'; form-action 'self'; frame-ancestors 'self'")


def target() -> Target:
    now = STORE.now
    return Target(now.model_url, now.model_name, STORE.secret("model.key"), now.reasoning_effort)


def screenshot(path: str) -> bytes:
    if path not in _shots:
        done = subprocess.run(openshell("base64", "-w0", path),
                              capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
        image = base64.b64decode(done.stdout)
        if done.returncode or not image.startswith(b"\x89PNG"):
            raise RuntimeError("the screenshot is gone")
        _shots[path] = image
    return _shots[path]


class Director:
    """Decides when the target box appears on the desktop and when it goes away."""

    def __init__(self) -> None:
        self.marks_on = False
        self._call, self._tool, self._page = 0, 0, 0

    def run(self) -> None:
        version = -1
        while True:
            version, live = LIVE.wait(version, 0.2)
            self.step(live)

    def step(self, live: dict) -> None:
        asked = next((t for t in map(self._asked, RECORDS.tasks) if t), None)
        tool = RECORDS.last_tool.get("seq", 0)
        if live["active"] and live["call"] != self._call:
            self._call = live["call"]
            VM.aim(None)  # The model is thinking again, so the last action is over.
        elif not live["active"] and live["call"] == self._call and live["tools"]:
            self._call = -live["call"]
            VM.aim(next((t for t in map(self._written, live["tools"]) if t), None))
        elif asked:
            VM.aim(asked)
        elif tool != self._tool:
            VM.aim(None)
        self._tool = tool
        page = RECORDS.page
        if self.marks_on and page["seq"] != self._page:
            self._page = page["seq"]
            VM.ask_marks(list(page["elements"]))

    def show_marks(self, on: bool) -> None:
        self.marks_on, self._page = on, 0
        if not on:
            VM.ask_marks([])

    @staticmethod
    def _asked(task: dict) -> dict | None:
        calls = (task["ask"] or {}).get("approvals") or []
        return next((t for t in (vmlink.target_of(c["tool"], c["args"]) for c in calls) if t), None)

    @staticmethod
    def _written(tool: dict) -> dict | None:
        try:
            return vmlink.target_of(tool["name"], json.loads(tool["args"]))
        except (ValueError, AttributeError, TypeError):
            return None  # Not a complete action.


DIRECTOR = Director()


def thread_list() -> list[dict]:
    threads: dict[str, dict] = {}
    for task in RECORDS.tasks:
        thread = thread_of(task["id"])
        title = threads[thread]["title"] if thread in threads else request_of(task["query"])[:90]
        threads = {**threads, thread: {"id": thread, "title": title, "status": task["status"], "task": task["id"],
                                       "ended": task["status"] in ENDED, "asks": bool(task["ask"])}}
    return [t for t in reversed(threads.values()) if t["id"] not in CHAT.cleared or not t["ended"]]


def thread_parts(thread: str) -> list[dict]:
    return [{**t, **CHAT.view(t), "query": request_of(t["query"]), "quiet": quiet(t)} for t in RECORDS.tasks if thread_of(t["id"]) == thread]


def quiet(task: dict) -> bool:
    """A task that should be working but shows no sign of it, for example because its run was cut off."""
    return (task["status"] in ("running", "planning", "pausing") and not LIVE.wait(-1, 0)[1]["active"]
            and time.time() - RECORDS.heard.get(task["id"], time.time()) > QUIET_SECONDS)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_GET(self) -> None:
        url = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if not self.local():
            return self.fail(403, "Open this page at " + ORIGIN)
        if url.path == "/" and "key" in query:
            return self.sign_in(query["key"])
        if not self.signed_in():
            return self.fail(401, "Open the private link that `noca-ui --link` shows.")
        self.guard(lambda: self.get(url.path, query))

    def do_POST(self) -> None:
        if not self.local() or self.headers.get("Origin") != ORIGIN or not self.signed_in():
            return self.fail(403, "Not allowed.")
        self.guard(self.post)

    def get(self, path: str, query: dict) -> None:
        thread = query.get("thread", "")
        if path in PAGES:
            name, kind = PAGES[path]
            return self.reply(200, (WEB / name).read_bytes(), kind + "; charset=utf-8")
        if path == "/config":
            password, now = STORE.secret("vnc.pass")[:VNC_PASSWORD_CHARS], STORE.now
            view = f"{now.desktop_url}/vnc.html?autoconnect=1&reconnect=1&resize=scale&view_only=1#password={quote(password, safe='')}"
            return self.json({"desktop": view, "label": now.label, "mode": now.default_mode, "ideas": now.ideas})
        if path == "/settings.json":
            return self.json(STORE.for_page())
        if path == "/stream" and (not thread or NAME.fullmatch(thread)):
            return self.stream(thread)
        if path == "/shot" and ARTIFACT.fullmatch(query.get("path", "")):
            return self.reply(200, screenshot(query["path"]), "image/png")
        if path == "/files" and NAME.fullmatch(thread):
            return self.json(vmlink.list_files(thread))
        if path == "/file" and NAME.fullmatch(thread) and query.get("name"):
            return self.file(thread, query["name"], "preview" in query)
        self.fail(404, "Not found.")

    def post(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= MAX_BODY:
            return self.fail(413, "Message too long.")
        body = json.loads(self.rfile.read(length))
        task = body.get("task") or ""
        if self.path == "/marks":
            DIRECTOR.show_marks(body.get("on") is True)
            return self.json({})
        if self.path == "/settings":
            return self.save_settings(body)
        if self.path in ("/models", "/test"):
            return self.try_model(body)
        if self.path in ("/clear", "/restore"):
            names = body.get("threads")
            if names is None and self.path == "/restore":
                CHAT.restore(None)
                return self.json({})
            if not isinstance(names, list) or not names or not all(isinstance(n, str) and NAME.fullmatch(n) for n in names):
                return self.fail(400, "Unknown chat.")
            (CHAT.clear if self.path == "/clear" else CHAT.restore)(set(names))
            return self.json({})
        if self.path == "/send":
            text, thread = str(body.get("text") or "").strip(), body.get("thread")
            if not text or len(text) > MAX_TEXT or body.get("mode") not in MODES or thread and not NAME.fullmatch(thread):
                return self.fail(400, f"Write a message of up to {MAX_TEXT} characters.")
            return self.json({"thread": thread_of(CHAT.send(text, thread, body["mode"]))})
        if not NAME.fullmatch(task):
            return self.fail(400, "Unknown task.")
        if self.path == "/stop":
            CHAT.stop(task)
            return self.json({})
        if self.path == "/mode":
            if body.get("mode") not in MODES:
                return self.fail(400, "Unknown permission.")
            CHAT.set_mode(task, body["mode"])
            return self.json({})
        if self.path == "/resume":
            CHAT.resume(task)
            return self.json({})
        if self.path == "/answer":
            decision, message = body.get("decision"), str(body.get("message") or "").strip()[:MAX_TEXT]
            if decision not in ("approve", "deny", None) or not decision and not message:
                return self.fail(400, "Approve, deny, or write an answer.")
            CHAT.answer(task, str(body.get("request")), decision, message)
            return self.json({})
        self.fail(404, "Not found.")

    def save_settings(self, body: dict) -> None:
        old = STORE.now
        new = STORE.save(body.get("settings") or {}, body.get("model_key"), body.get("vnc_password"))
        if new.sandbox != old.sandbox:
            RECORDS.restart()
        if new.vm_ssh != old.vm_ssh:
            VM.restart()
        self.json(STORE.for_page())

    def try_model(self, body: dict) -> None:
        """Uses what is typed on the page, so that it can be tried before it is saved."""
        wanted = checked({k: body.get(k) or "" for k in ("model_url", "model_name", "reasoning_effort")})
        # The saved key is only used for the server it was saved for.
        saved = STORE.secret("model.key") if origin(wanted.model_url) == origin(STORE.now.model_url) else ""
        key = str(body.get("model_key") or "") or saved
        if self.path == "/models":
            return self.json({"models": model.names(wanted.model_url, key)})
        self.json(model.test(wanted.model_url, wanted.model_name, key, wanted.reasoning_effort))

    def stream(self, thread: str) -> None:
        """Server-sent events: everything the page shows, sent when it changes."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        sent = {"records": -1, "live": -1, "vm": -1}
        counts: dict[str, int] = {}
        ping = time.time()
        while True:
            version = RECORDS.version
            if version != sent["records"]:
                sent["records"] = version
                parts = thread_parts(thread)
                self.event("threads", {"threads": thread_list(), "connected": RECORDS.connected})
                for part in parts:
                    entries = RECORDS.entries.get(part["id"], ())
                    fresh = entries[counts.get(part["id"], 0):]
                    counts = {**counts, part["id"]: len(entries)}
                    self.event("part", {**part, "entries": fresh, "ended": part["status"] in ENDED})
            live_version, live = LIVE.wait(sent["live"], 0)
            if live_version != sent["live"]:
                sent["live"] = live_version
                self.event("live", live)
            if VM.version != sent["vm"]:
                sent["vm"] = VM.version
                self.event("vm", VM.state)
            if time.time() - ping > PING_SECONDS:
                ping = time.time()
                self.event("ping", {})
            time.sleep(TICK)

    def event(self, kind: str, data: object) -> None:
        self.wfile.write(f"event: {kind}\ndata: {json.dumps(data)}\n\n".encode())
        self.wfile.flush()

    def file(self, thread: str, name: str, preview: bool) -> None:
        suffix = Path(name).suffix.lower()
        if preview and suffix in vmlink.OFFICE:
            return self.reply(200, vmlink.preview_pdf(thread, name), "application/pdf")
        body = vmlink.read_file(thread, name)
        if preview and suffix in SHOWN:
            return self.reply(200, body, SHOWN[suffix])
        # Anything else is only offered as a download: the model made it, so it must not run in this page.
        self.reply(200, body, "application/octet-stream",
                   {"Content-Disposition": "attachment; filename*=UTF-8''" + quote(Path(name).name)})

    def guard(self, action) -> None:
        try:
            action()
        except (BrokenPipeError, ConnectionResetError):
            pass  # The browser tab was closed or reloaded.
        except subprocess.TimeoutExpired:
            self.fail(504, "That took too long. Check the connection and try again.")
        except (ValueError, TypeError) as error:
            self.fail(400, str(error))
        except (RuntimeError, KeyError, OSError) as error:
            print(f"{self.path.split('?')[0]}: {error!r}", file=sys.stderr, flush=True)
            self.fail(502, plain(error))

    def local(self) -> bool:
        # Other websites must not be able to read this page through a rebound DNS name.
        return self.headers.get("Host") == f"127.0.0.1:{PORT}"

    def signed_in(self) -> bool:
        cookie = SimpleCookie(self.headers.get("Cookie") or "").get(COOKIE)
        return bool(cookie) and hmac.compare_digest(cookie.value.encode(), TOKEN.encode())

    def sign_in(self, key: str) -> None:
        if not hmac.compare_digest(key.encode(), TOKEN.encode()):
            return self.fail(401, "This link is not valid any more.")
        self.reply(303, b"", "text/plain", {"Location": "/", "Set-Cookie":
                   f"{COOKIE}={TOKEN}; HttpOnly; SameSite=Strict; Path=/; Max-Age=31536000"})

    def json(self, data: object) -> None:
        self.reply(200, json.dumps(data).encode(), "application/json")

    def fail(self, code: int, message: str) -> None:
        self.reply(code, json.dumps({"error": message}).encode(), "application/json")

    def reply(self, code: int, body: bytes, kind: str, extra: dict | None = None) -> None:
        try:
            self.send_response(code)
            headers = {"Content-Type": kind, "Content-Length": str(len(body)), "Cache-Control": "no-store",
                       "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                       "Content-Security-Policy": policy(), **(extra or {})}
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # The browser tab was closed or reloaded.

    def log_message(self, *_: object) -> None:
        pass


def serve(port: int, handler: type[BaseHTTPRequestHandler]) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    return server


def main() -> None:
    options = argparse.ArgumentParser(prog="noca-ui", description="Web page for NOCA. Without options it runs the server.")
    options.add_argument("--link", action="store_true", help="show the private link that opens the page")
    options.add_argument("--tap-key", action="store_true", help="show the key NOCA's router uses for the model tap")
    chosen = options.parse_args()
    if chosen.link:
        return print(f"{ORIGIN}/?key={TOKEN}")
    if chosen.tap_key:
        return print(STORE.token(TAP_TOKEN_FILE))
    tap, site = serve(TAP_PORT, tap_handler(LIVE, target, STORE.token(TAP_TOKEN_FILE))), serve(PORT, Handler)
    for work in (tap.serve_forever, RECORDS.follow, VM.follow, CHAT.watch, DIRECTOR.run):
        threading.Thread(target=work, daemon=True).start()
    print(f"NOCA UI: {ORIGIN}", flush=True)
    site.serve_forever()


if __name__ == "__main__":
    main()
