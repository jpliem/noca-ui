"""The model address NOCA uses. It passes each call to the model chosen in Settings, and shows the reply while it is written.

NOCA records a reply only once it is complete, and changing its model needs a restart. Its router therefore sends
every call here. The caller must know the tap's own key, because this process adds the real one.
"""
import hmac
import json
import sys
import threading
import time
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler
from typing import Callable, NamedTuple

import noca_ui.model as model

UPSTREAM_TIMEOUT = 600
MAX_BODY = 64 << 20
IDLE = {"call": 0, "active": False, "thinking": "", "text": "", "tools": []}


class Target(NamedTuple):
    url: str
    name: str
    key: str
    effort: str = ""


class LiveState:
    """The newest model reply. Every change publishes a new snapshot."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._version, self._snapshot, self._calls = 0, IDLE, 0

    def begin(self) -> int:
        with self._changed:
            self._calls += 1
            self._publish({**IDLE, "call": self._calls, "active": True, "started": time.time()})
            return self._calls

    def add(self, call: int, delta: dict) -> None:
        with self._changed:
            now = self._snapshot
            if now["call"] != call:
                return  # A newer call is on screen.
            tools = list(now["tools"])
            for part in delta.get("tool_calls") or []:
                index, function = part.get("index", 0), part.get("function") or {}
                tools += [{"name": "", "args": ""}] * (index + 1 - len(tools))
                tools[index] = {"name": tools[index]["name"] + (function.get("name") or ""),
                                "args": tools[index]["args"] + (function.get("arguments") or "")}
            # Servers use either name for the thinking.
            thinking = delta.get("reasoning_content") or delta.get("reasoning") or ""
            self._publish({**now, "tools": tools, "text": now["text"] + (delta.get("content") or ""),
                           "thinking": now["thinking"] + thinking})

    def end(self, call: int) -> None:
        with self._changed:
            if self._snapshot["call"] == call:
                self._publish({**self._snapshot, "active": False})

    def wait(self, seen: int, timeout: float) -> tuple[int, dict]:
        with self._changed:
            self._changed.wait_for(lambda: self._version != seen, timeout)
            return self._version, self._snapshot

    def _publish(self, snapshot: dict) -> None:
        self._snapshot, self._version = snapshot, self._version + 1
        self._changed.notify_all()


def adjusted(body: bytes, target: Target) -> bytes:
    """NOCA's request, for the chosen model."""
    data = json.loads(body)
    if target.name:
        data = {**data, "model": target.name}
    if target.effort == "omit":
        data = {k: v for k, v in data.items() if k != "reasoning_effort"}
    elif target.effort:
        data = {**data, "reasoning_effort": target.effort}
    return json.dumps(data).encode()


def tap_handler(state: LiveState, target: Callable[[], Target], token: str) -> type[BaseHTTPRequestHandler]:
    class Tap(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if not hmac.compare_digest((self.headers.get("Authorization") or "").encode(), f"Bearer {token}".encode()):
                return self.send_error(401)
            length = int(self.headers.get("Content-Length") or 0)
            if self.path != "/v1/chat/completions" or not 0 < length <= MAX_BODY:
                return self.send_error(404)
            to = target()
            try:
                body = adjusted(self.rfile.read(length), to)
            except (ValueError, TypeError, AttributeError):
                return self.send_error(400)
            call, connection, started = state.begin(), None, False
            try:
                connection, reply = model.request(to.url, "/chat/completions", to.key, body, self.headers.get("Accept") or "*/*", UPSTREAM_TIMEOUT)
                started = True
                self.send_response(reply.status)
                self.send_header("Content-Type", reply.headers.get("Content-Type", "application/json"))
                self.end_headers()
                while line := reply.readline():
                    self.wfile.write(line)
                    self.wfile.flush()
                    self._show(call, line)
            except (OSError, HTTPException) as error:
                if started and isinstance(error, (BrokenPipeError, ConnectionResetError)):
                    return  # NOCA gave up on the call; closing the connection stops the model too.
                print(f"model server: {error!r}", file=sys.stderr, flush=True)
                if not started:
                    self.send_error(502, "The model server is not reachable")
            finally:
                if connection:
                    connection.close()
                state.end(call)

        @staticmethod
        def _show(call: int, line: bytes) -> None:
            if not line.startswith(b"data: {"):
                return
            try:
                choices = json.loads(line[6:]).get("choices") or []
            except ValueError:
                return  # Display only: NOCA already received the original bytes.
            for choice in choices:
                state.add(call, choice.get("delta") or {})

        def log_message(self, *_: object) -> None:
            pass

    return Tap
