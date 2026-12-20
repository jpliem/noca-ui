"""Runs inside the VM: reports the mouse position and where a page element is on the screen.

Reads one JSON command per line: {"op": "track", "index": 25, "target_id": null} or {"op": "track"} to stop,
and {"op": "marks", "indexes": [...]}. Writes one JSON line for every change.
NOCA's element numbers are Chromium's own node ids, so Chromium can say where each one is.
"""
import ctypes
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import websocket

TICK = 0.08
BOX_TICK = 0.4
MAX_MARKS = 300
TEXT = "function(){return (this.innerText||this.value||this.placeholder||this.ariaLabel||this.title||'').trim().slice(0,80)}"
VIEW = "JSON.stringify([screenX,screenY,outerHeight-innerHeight,innerWidth,innerHeight,document.visibilityState,devicePixelRatio,performance.timeOrigin])"


class Page:
    """The browser tab that holds an element."""

    def __init__(self, info: dict) -> None:
        self.info, self.n = info, 0
        self.socket = websocket.create_connection(info["webSocketDebuggerUrl"], suppress_origin=True, timeout=3)

    def call(self, method: str, **params: object) -> dict:
        self.n += 1
        self.socket.send(json.dumps({"id": self.n, "method": method, "params": params}))
        while True:
            reply = json.loads(self.socket.recv())
            if reply.get("id") == self.n:
                return reply.get("result") or {}

    def view(self) -> list:
        return json.loads(self.call("Runtime.evaluate", expression=VIEW, returnByValue=True)["result"]["value"])

    def rect(self, index: int, view: list) -> dict | None:
        """The element's rectangle in desktop pixels, cut to the visible part of the page."""
        model = self.call("DOM.getBoxModel", backendNodeId=index).get("model")
        if not model:
            return None
        left, top, bars, width, height, _, ratio, _ = view
        xs, ys = model["border"][::2], model["border"][1::2]
        x1, x2 = max(0, min(xs)), min(width, max(xs))
        y1, y2 = max(0, min(ys)), min(height, max(ys))
        inside = x2 > x1 and y2 > y1
        return {"x": left + x1 * ratio, "y": top + bars + y1 * ratio, "width": max(0, x2 - x1) * ratio,
                "height": max(0, y2 - y1) * ratio, "inside": inside}

    def text(self, index: int) -> str:
        node = self.call("DOM.resolveNode", backendNodeId=index).get("object") or {}
        if not node.get("objectId"):
            return ""
        done = self.call("Runtime.callFunctionOn", objectId=node["objectId"], functionDeclaration=TEXT, returnByValue=True)
        return (done.get("result") or {}).get("value") or ""

    def front(self) -> None:
        self.call("Page.bringToFront")

    def close(self) -> None:
        self.socket.close()


def debug_port() -> int | None:
    for path in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            found = re.search(rb"--remote-debugging-port=(\d+)", path.read_bytes())
        except OSError:
            continue  # The process has just ended.
        if found and int(found[1]):
            return int(found[1])
    return None


def open_page(index: int | None, target: str | None) -> Page | None:
    """The tab NOCA named, else the visible tab that has this element."""
    port = debug_port()
    if not port:
        return None
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=3) as reply:
        infos = [t for t in json.load(reply) if t["type"] == "page" and "webSocketDebuggerUrl" in t]
    if target:
        infos = [t for t in infos if t["id"].endswith(target)]
    hidden = None
    for info in infos:
        page = Page(info)
        if index is not None and not page.call("DOM.describeNode", backendNodeId=index).get("node"):
            page.close()
        elif page.view()[5] == "visible":
            if hidden:
                hidden.close()
            return page
        elif hidden:
            page.close()
        else:
            hidden = page
    return hidden


def send(**line: object) -> None:
    sys.stdout.write(json.dumps(line) + "\n")
    sys.stdout.flush()


class Tracker:
    def __init__(self) -> None:
        self.want: dict = {}

    def run(self) -> None:
        current, page, last, label, loaded = {}, None, None, "", None
        while True:
            want = self.want
            try:
                if want is not current:
                    if page:
                        page.close()
                    current, page, label = want, None, ""
                    if want.get("index") is not None:
                        page = open_page(want["index"], want.get("target_id"))
                        if page:
                            page.front()
                            subprocess.run(["xdotool", "search", "--onlyvisible", "--class", "chromium", "windowactivate"],
                                           capture_output=True, timeout=3)
                            label = page.text(want["index"])
                            loaded = page.view()[7]
                view = page.view() if page else None
                # After a click opens another page, the same number means a different element there.
                box = page.rect(want["index"], view) if view and view[7] == loaded else None
                box = {**box, "label": label, "index": want["index"]} if box else None
            except (OSError, ValueError, KeyError, websocket.WebSocketException, subprocess.TimeoutExpired) as error:
                print(f"box: {error!r}", file=sys.stderr, flush=True)
                box = None
            if box != last:
                last = box
                send(type="box", box=box)
            until = time.time() + BOX_TICK
            while time.time() < until and self.want is current:
                time.sleep(0.02)


def marks(indexes: list[int]) -> list[dict]:
    page = open_page(indexes[0], None) if indexes else None
    if not page:
        return []
    try:
        view = page.view()
        rects = [(i, page.rect(i, view)) for i in indexes[:MAX_MARKS]]
        return [{**r, "index": i} for i, r in rects if r and r["inside"]]
    finally:
        page.close()


def watch_mouse() -> None:
    x11 = ctypes.CDLL("libX11.so.6")
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    x11.XDefaultRootWindow.restype = ctypes.c_ulong
    display = x11.XOpenDisplay(None)
    if not display:
        raise SystemExit("cannot open the desktop")
    root, last = x11.XDefaultRootWindow(display), None
    size = (ctypes.c_int * 2)()
    place, rest = ctypes.c_int(), ctypes.c_uint()
    owner = ctypes.c_ulong()
    window, number, mask = ctypes.c_ulong(), ctypes.c_int(), ctypes.c_uint()
    x, y = ctypes.c_int(), ctypes.c_int()
    beat = 0.0
    while True:
        x11.XQueryPointer(ctypes.c_void_p(display), ctypes.c_ulong(root), ctypes.byref(window), ctypes.byref(window),
                          ctypes.byref(x), ctypes.byref(y), ctypes.byref(number), ctypes.byref(number), ctypes.byref(mask))
        if (x.value, y.value) != last or time.time() - beat > 10:
            # The desktop can be resized, so its size is read again now and then.
            x11.XGetGeometry(ctypes.c_void_p(display), ctypes.c_ulong(root), ctypes.byref(owner), ctypes.byref(place), ctypes.byref(place),
                             ctypes.byref(size, 0), ctypes.byref(size, ctypes.sizeof(ctypes.c_int)), ctypes.byref(rest), ctypes.byref(rest))
            last, beat = (x.value, y.value), time.time()
            send(type="mouse", x=x.value, y=y.value, screen=list(size))
        time.sleep(TICK)


def main() -> None:
    os.environ.setdefault("DISPLAY", ":1")
    os.environ.setdefault("XAUTHORITY", str(Path.home() / ".Xauthority"))
    tracker = Tracker()
    threading.Thread(target=watch_mouse, daemon=True).start()
    threading.Thread(target=tracker.run, daemon=True).start()
    for line in sys.stdin:
        command = json.loads(line)
        if command["op"] == "track":
            tracker.want = command
        elif command["op"] == "marks":
            try:
                send(type="marks", marks=marks(command["indexes"]))
            except (OSError, ValueError, KeyError, websocket.WebSocketException) as error:
                print(f"marks: {error!r}", file=sys.stderr, flush=True)
                send(type="marks", marks=[])


if __name__ == "__main__":
    main()
