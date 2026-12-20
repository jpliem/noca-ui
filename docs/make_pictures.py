"""Makes the pictures in the README. Everything in them is made up: a pretend NOCA, a drawn desktop and an invented website.

    pip install -e .[test] && python docs/make_pictures.py     (needs Chrome and ffmpeg)
"""
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

HERE = Path(__file__).parent
WORK = tempfile.TemporaryDirectory()
os.environ["NOCA_UI_CONFIG"] = WORK.name  # Never the settings of the person who runs this.
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "tests")]

from playwright.sync_api import Page, expect, sync_playwright  # noqa: E402
from test_flow import PretendNoca  # noqa: E402

from noca_ui import chat, server, vmlink  # noqa: E402

REQUEST = "Find 3 easy lake walks and make a one-page Word plan"
CARDS = ("Birch Loop", "4 km · easy", "#8fb996"), ("Heron Shore", "6 km · easy", "#7aa5c4"), ("Old Mill Path", "5 km · easy", "#d1a866")
BUTTON = {"x": 191, "y": 763, "width": 190, "height": 58}
STYLE = """body{margin:0;background:#27506b;overflow:hidden;font:26px system-ui;color:#22303a}#all{width:1920px;height:1080px;position:relative;transform-origin:0 0}
#bar{height:44px;background:#162733;color:#dce6ec;padding:6px 20px;box-sizing:border-box;font-size:20px}#win{position:absolute;inset:84px 90px 60px;background:#fff;border-radius:12px;overflow:hidden}
#url{background:#e7ebee;padding:14px 22px;font-size:22px}#url b{background:#fff;border-radius:20px;padding:6px 24px;font-weight:400;display:inline-block;width:900px}
h1{font-size:50px;margin:44px 70px 6px}p{margin:0 70px}.c{position:absolute;top:330px;width:480px;height:430px;border:1px solid #ccd5da;border-radius:12px;overflow:hidden}.c i{display:block;height:200px}
.c h2{margin:22px 24px 4px;font-size:32px}.c p{margin:0 24px}.c u{position:absolute;left:24px;bottom:24px;text-decoration:none;background:#1f5c48;color:#fff;border-radius:8px;width:190px;line-height:58px;text-align:center}"""


def desktop(detail: bool) -> str:
    if detail:
        body = "<h1>Birch Loop</h1><p>4 km · easy · about 1 hour</p><p style='margin-top:40px;max-width:1100px'>A flat path around the north side of the lake. Start at the boat house. There are benches every few hundred metres and a small café half way.</p><i style='display:block;margin:50px 70px;height:360px;border-radius:12px;background:#8fb996'></i>"
    else:
        body = "<h1>Lake walks</h1><p>12 walks, sorted by how easy they are</p>" + "".join(
            f"<div class=c style='left:{76 + n * 530}px'><i style='background:{color}'></i><h2>{name}</h2><p>{text}</p><u>Open walk</u></div>" for n, (name, text, color) in enumerate(CARDS))
    return (f"<!DOCTYPE html><meta charset=utf-8><style>{STYLE}</style><div id=all><div id=bar>Applications</div><div id=win><div id=url><b>lakewalks.example"
            f"{'/birch-loop' if detail else ''}</b></div>{body}</div></div><script>onresize=()=>{{all.style.transform=`scale(${{innerWidth/1920}})`}};onresize()</script>")


class Desktop(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(desktop("detail" in self.path).encode())

    def log_message(self, *_: object) -> None:
        pass


def think(text: str) -> int:
    call = server.LIVE.begin()
    server.LIVE.add(call, {"reasoning_content": text})
    return call


def browse(command: str, **args: object) -> dict:
    return {"part_kind": "tool-call", "tool_name": "browser", "args": {"command": command, **args}}


def open_walk(page: Page) -> None:
    expect(page.locator("#desktop[src]")).to_be_attached()
    page.evaluate("const d = document.getElementById('desktop'); d.src = d.src.replace('vnc.html?', 'vnc.html?detail&')")
    expect(page.frame_locator("#desktop").locator("h1")).to_have_text("Birch Loop")


def main() -> None:
    noca, vm = PretendNoca(), vmlink.VmLink()
    vm._set(connected=True, mouse={"x": 1130, "y": 640})
    view, site = server.serve(0, Desktop), server.serve(0, server.Handler)
    server.STORE.save({"model_name": "my-model", "model_label": "my-model", "desktop_url": f"http://127.0.0.1:{view.server_port}",  # Chrome draws a frame from another host too small in these pictures.
                      
                       "ideas": [REQUEST, "Compare 5 laptops under $900 in an Excel file", "Turn this week's notes into 5 slides"]})
    server.RECORDS, server.CHAT, server.VM = noca.records, chat.Chat(noca.records), vm
    server.PORT, server.ORIGIN = site.server_port, f"http://127.0.0.1:{site.server_port}"
    chat.noca = noca
    files: list[dict] = []
    vmlink.list_files = lambda _: files
    for work in (view.serve_forever, site.serve_forever, server.CHAT.watch):
        threading.Thread(target=work, daemon=True).start()
    for number, (title, end) in enumerate((("Put the opening hours of 4 museums in a table", "succeeded"), ("Make 5 slides about composting", "succeeded"))):
        noca.tasks[f"old{number}"] = (title, end, "Done")
    noca.publish()
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1360, "height": 800}, device_scale_factor=2)
        frames: list[Path] = []

        def shoot(name: str, **options: object) -> None:
            page.evaluate("document.activeElement.blur()")
            page.screenshot(path=HERE / f"{name}.png", animations="disabled", **options)

        def frame() -> None:
            page.wait_for_timeout(450)  # Let the pointer finish its move.
            frames.append(Path(WORK.name) / f"{len(frames)}.png")
            page.screenshot(path=frames[-1], animations="disabled")

        page.goto(f"{server.ORIGIN}/?key={server.TOKEN}")
        expect(page.locator("#threads button")).to_have_count(2)
        page.fill("#text", REQUEST)
        frame()
        page.click("#send")
        expect(page.locator("#state")).to_have_text("Working")
        task = next(reversed(noca.tasks))
        noca.says(task, {"part_kind": "thinking", "content": "I need a page that lists lake walks and says how hard they are."}, browse("navigate", url="https://lakewalks.example"))
        noca.event(task, "audit", event="tool_finished", tool="browser", result={"result": {"interactive_elements": "[7]<a />\n\tOpen walk: Birch Loop"}})
        call = think("The list is sorted by how easy the walks are. The first three are all easy. I will open Birch Loop first and note")
        expect(page.locator("#now")).to_contain_text("Birch Loop")
        frame()
        server.LIVE.add(call, {"reasoning_content": " the length and where it starts."})
        server.LIVE.end(call)
        noca.says(task, {"part_kind": "thinking", "content": "The first three are all easy. I will open Birch Loop first and note the length and where it starts."})
        noca.says(task, browse("click", index=7))
        vm._set(box={**BUTTON, "inside": True, "label": "Open walk: Birch Loop", "index": 7})
        noca.set(task, "awaiting_input", {"approvals": [{"tool": "browser", "call_id": "c1", "args": {"command": "click", "index": 7}}]})
        expect(page.get_by_role("button", name="Approve", exact=True)).to_be_visible()
        frame()
        shoot("approve")
        page.get_by_role("button", name="Approve", exact=True).click()
        expect(page.locator("#state")).to_have_text("Working")
        vm._set(box=None)
        open_walk(page)
        call = think("4 km, about an hour, starts at the boat house. Two more walks, then I write the plan.")
        expect(page.locator("#now")).to_contain_text("boat house")
        frame()
        server.LIVE.end(call)
        noca.says(task, {"part_kind": "tool-call", "tool_name": "terminal", "args": {"command": "write_file", "path": "Lake walks.docx"}})
        files.append({"name": "Lake walks.docx", "size": 18400, "time": time.time()})
        noca.set(task, "succeeded", final="The plan has Birch Loop, Heron Shore and Old Mill Path, with length, time and starting point. It is one page.")
        expect(page.locator(".final")).to_be_visible()
        page.reload()
        expect(page.locator(".file")).to_be_visible()
        open_walk(page)
        frame()
        page.emulate_media(color_scheme="dark")
        shoot("finished-dark")
        page = page.context.browser.new_page(viewport={"width": 1360, "height": 880}, device_scale_factor=2)
        page.goto(f"{server.ORIGIN}/?key={server.TOKEN}")
        page.goto(f"{server.ORIGIN}/settings")
        expect(page.locator("#save")).to_be_enabled()
        page.evaluate("document.getElementById('model_url').value = 'http://127.0.0.1:11434/v1'")
        shoot("settings", clip={"x": 300, "y": 0, "width": 760, "height": 880})
        browser.close()
    inputs = [part for f in frames for part in ("-loop", "1", "-t", "2.4", "-i", str(f))]
    joined = "".join(f"[{n}:v]" for n in range(len(frames)))
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex",
                    f"{joined}concat=n={len(frames)},fps=5,scale=1360:-1:flags=lanczos,split[a][b];[a]palettegen=stats_mode=full[p];[b][p]paletteuse=dither=none",
                    str(HERE / "demo.gif")], check=True)


if __name__ == "__main__":
    main()
    os._exit(0)  # The servers and followers run forever.
