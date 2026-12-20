"""Every button of the page in a real browser, with a pretend NOCA behind it. Needs Playwright and Chrome, and is skipped without them."""
import json
import os
import re
import threading
import time

import pytest

playwright = pytest.importorskip("playwright.sync_api")
from noca_ui import chat, server, vmlink  # noqa: E402
from noca_ui.records import Records  # noqa: E402

expect = playwright.expect
SHOTS = os.environ.get("NOCA_UI_SHOTS")  # A folder for pictures of each state.
CLICK = {"tool": "browser", "call_id": "c1", "args": {"command": "click", "index": 3}}


class PretendNoca:
    """Keeps tasks the way NOCA does. `after` says what a task does when it starts or continues."""

    def __init__(self) -> None:
        self.records, self.tasks, self.asks, self.calls = Records(), {}, {}, []
        self.after, self.refuse, self.gate, self.seq, self.asked = [], "", threading.Event(), 0, 0
        self.gate.set()
        self.publish()

    def publish(self) -> None:
        self.records.apply({"type": "tasks", "tasks": [[i, q, s, self.seq, json.dumps({"conclusion": f}) if f else None] for i, (q, s, f) in self.tasks.items()],
                            "asks": [[t, r, json.dumps(p)] for t, (r, p) in self.asks.items()]})

    def set(self, task: str, status: str, ask: dict | None = None, final: str = "") -> None:
        self.tasks[task] = (self.tasks[task][0], status, final)
        self.asks.pop(task, None)
        if ask:
            self.asked += 1
            self.asks[task] = (f"r{self.asked}", ask)
        self.publish()

    def event(self, task: str, kind: str, **data) -> None:
        self.seq += 1
        self.records.apply({"type": "event", "task": task, "seq": self.seq, "kind": kind, "data": data})

    def says(self, task: str, *parts: dict) -> None:
        self.event(task, "audit", event="model_response", response={"parts": list(parts)})

    def __call__(self, command: str, *args: str) -> None:
        self.calls.append(command)
        self.gate.wait(10)
        if self.refuse:
            raise RuntimeError(self.refuse)
        options = dict(zip(args[::2], args[1::2]))
        task = options["--task-id"]
        if command == "start":
            if task not in self.tasks:
                self.tasks[task] = (options["--query"], "running", "")
            self.set(task, **(self.after.pop(0) if self.after else {"status": "running"}))
        elif command == "respond":
            payload = self.asks.pop(task)[1]
            words = {"answer": options["--message"]} if "--message" in options else {"decision": options["--decision"]}
            self.event(task, "person", **payload, **words)
            self.publish()
        elif command == "inject":
            self.event(task, "person", message=options["--message"])
        elif command == "stop" and self.tasks[task][1] != "running":
            self.set(task, "stopped")


@pytest.fixture(scope="module")
def chrome():
    with playwright.sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="chrome")
        except playwright.Error as error:
            pytest.skip(f"Chrome does not start: {error}")
        yield browser
        browser.close()


@pytest.fixture
def ui(chrome, monkeypatch, request):
    noca, link = PretendNoca(), vmlink.VmLink()
    link._set(connected=True)
    talk = chat.Chat(noca.records)
    talk._modes, talk.cleared = {}, frozenset()
    site = server.serve(0, server.Handler)
    for name, value in {"RECORDS": noca.records, "CHAT": talk, "VM": link, "PORT": site.server_port,
                        "ORIGIN": f"http://127.0.0.1:{site.server_port}"}.items():
        monkeypatch.setattr(server, name, value)
    monkeypatch.setattr(chat, "noca", noca)
    monkeypatch.setattr(vmlink, "list_files", lambda _: [{"name": "Plan.docx", "size": 24000, "time": time.time()}])
    for work in (site.serve_forever, talk.watch):
        threading.Thread(target=work, daemon=True).start()
    page = chrome.new_page(viewport={"width": 1440, "height": 860})
    problems: list[str] = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(f"{server.ORIGIN}/?key={server.TOKEN}")
    expect(page.locator("#ideas button").first).to_be_visible()
    yield page, noca
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/{re.sub('[^a-z_]', '', request.node.name)}.png")
    noca.gate.set()
    page.close()
    site.shutdown()
    assert problems == []


def write(page, text: str) -> None:
    page.fill("#text", text)
    page.click("#send")


def button(page, name: str):
    return page.get_by_role("button", name=name, exact=True)


def begin(page, noca, **first) -> str:
    noca.after = [first or {"status": "running"}]
    write(page, "Plan a trip")
    expect(page).to_have_url(re.compile("thread="))
    return next(reversed(noca.tasks))


def test_send_needs_text_and_shows_the_message_at_once(ui):
    page, noca = ui
    expect(page.locator("#send")).to_be_disabled()
    button(page, page.locator("#ideas button").first.inner_text()).click()
    expect(page.locator("#send")).to_be_enabled()
    noca.gate.clear()
    write(page, "Plan a trip")
    expect(page.locator(".you")).to_have_text("Plan a trip")
    expect(page.locator("#state")).to_have_text("Starting…")
    expect(page.locator("#send")).to_be_disabled()
    noca.gate.set()
    expect(page.locator("#state")).to_have_text("Working")
    expect(page.locator(".you")).to_have_count(1)
    expect(page.locator("#title")).to_have_text("Plan a trip")


def test_a_failed_start_gives_the_text_back(ui):
    page, noca = ui
    noca.refuse = "exit status 124"
    write(page, "Plan a trip")
    expect(page.locator("#problem")).to_have_text("NOCA took too long to answer. Try again in a moment.")
    expect(page.locator("#text")).to_have_value("Plan a trip")
    expect(page.locator(".you")).to_have_count(0)
    expect(page.locator("#empty")).to_be_visible()
    expect(page.locator("#send")).to_be_enabled()


def test_approve_and_deny(ui):
    page, noca = ui
    task = begin(page, noca, status="awaiting_input", ask={"approvals": [CLICK]})
    expect(page.locator("#state")).to_have_text("Waits for your approval")
    noca.gate.clear()
    button(page, "Approve").click()
    expect(page.locator("#state")).to_have_text("Continuing…")
    expect(page.locator("#ask")).to_be_hidden()
    expect(page.locator("#resume")).to_be_hidden()
    noca.gate.set()
    expect(page.locator("#state")).to_have_text("Working")
    noca.set(task, "awaiting_input", {"approvals": [CLICK]})
    expect(page.locator("#ask")).to_contain_text("the page changed before it could start")
    button(page, "Deny").click()
    expect(page.locator("#parts")).to_contain_text("You denied this.")
    expect(page.locator("#state")).to_have_text("Working")


def test_approve_everything_from_now_on(ui):
    page, noca = ui
    task = begin(page, noca, status="awaiting_input", ask={"approvals": [CLICK]})
    button(page, "Approve everything from now on").click()
    expect(page.locator("#state")).to_have_text("Working")
    expect(page.locator("#mode")).to_have_value("none")
    noca.set(task, "awaiting_input", {"approvals": [{**CLICK, "call_id": "c2"}]})
    expect(page.locator("#state")).to_have_text("Working")
    page.select_option("#mode", "all")
    expect(page.locator("#mode")).to_be_enabled()
    noca.set(task, "awaiting_input", {"approvals": [{**CLICK, "call_id": "c3"}]})
    expect(button(page, "Approve")).to_be_visible()


def test_never_ask_is_fixed_while_the_task_runs(ui):
    page, noca = ui
    page.select_option("#mode", "none")
    begin(page, noca)
    expect(page.locator("#mode")).to_have_value("none")
    expect(page.locator("#mode")).to_be_disabled()


def test_an_interruption_is_explained_and_goes_on_after_one_click(ui):
    page, noca = ui
    moved = {"question": "Recovery required (target_changed). Interrupted steps: s."}
    begin(page, noca, status="awaiting_input", ask={"question": "Recovery required (unresolved_action). Interrupted steps: s."})
    expect(page.locator("#ask")).to_contain_text("does not know whether that worked")
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/interrupted.png")
    noca.after = [{"status": "awaiting_input", "ask": moved}, {"status": "awaiting_input", "ask": moved}, {"status": "running"}]
    button(page, "Look again and continue").click()
    expect(page.locator("#state")).to_have_text("Working")
    assert noca.calls.count("respond") == 3
    expect(page.locator(".you")).to_have_count(2)


def test_a_question_is_answered_in_the_message_box(ui):
    page, noca = ui
    begin(page, noca, status="awaiting_input", ask={"question": "Which city?"})
    expect(page.locator("#ask")).to_contain_text("Which city?")
    expect(page.locator("#send")).to_have_text("Answer")
    write(page, "Kuala Lumpur")
    expect(page.locator("#state")).to_have_text("Working")
    expect(page.locator(".you").last).to_have_text("Kuala Lumpur")
    assert "inject" not in noca.calls


def test_correct_stop_and_try_again(ui):
    page, noca = ui
    task = begin(page, noca)
    write(page, "Make it cheaper")
    expect(page.locator(".you").last).to_have_text("Make it cheaper")
    expect(page.locator("#problem")).to_be_hidden()
    page.click("#stop")
    expect(page.locator("#state")).to_have_text("Stopping after this step…")
    expect(page.locator("#stop")).to_be_hidden()
    noca.set(task, "stopped")
    expect(page.locator(".final")).to_contain_text("You stopped this task")
    button(page, "Try again").click()
    expect(page.locator("#state")).to_have_text("Working")
    expect(page.locator(".again")).to_be_hidden()
    expect(page.locator(".you")).to_have_count(3)
    assert list(noca.tasks) == [task, task + ".2"]


@pytest.mark.parametrize("status", ["paused", "interrupted", "awaiting_input"])
def test_a_task_that_does_not_run_can_continue(ui, status):
    page, noca = ui
    begin(page, noca, status=status)
    page.click("#resume")
    expect(page.locator("#state")).to_have_text("Working")
    expect(page.locator("#resume")).to_be_hidden()


def test_planning_cannot_be_corrected_but_can_be_stopped(ui):
    page, noca = ui
    begin(page, noca, status="planning")
    expect(page.locator("#hint")).to_have_text("You can write to it in a moment.")
    page.fill("#text", "more")
    expect(page.locator("#send")).to_be_disabled()
    expect(page.locator("#stop")).to_be_enabled()


def test_another_chat_that_has_not_ended_blocks_and_can_be_opened(ui):
    page, noca = ui
    begin(page, noca, status="awaiting_input", ask={"approvals": [CLICK]})
    page.fill("#text", "draft for this chat")
    button(page, "New chat").click()
    expect(page.locator("#text")).to_have_value("")
    page.fill("#text", "Something else")
    expect(page.locator("#other")).to_contain_text("“Plan a trip” waits for you")
    expect(page.locator("#send")).to_be_disabled()
    button(page, "Open it").click()
    expect(button(page, "Approve")).to_be_visible()
    expect(page.locator("#text")).to_have_value("draft for this chat")
    page.click("#stop")
    button(page, "New chat").click()
    expect(page.locator("#text")).to_have_value("Something else")
    expect(page.locator("#send")).to_be_enabled()


def test_a_failed_answer_can_be_tried_again(ui):
    page, noca = ui
    begin(page, noca, status="awaiting_input", ask={"approvals": [CLICK]})
    noca.refuse = "control_pending"
    button(page, "Approve").click()
    expect(page.locator("#problem")).to_contain_text("has not read your last message")
    noca.refuse = ""
    button(page, "Approve").click()
    expect(page.locator("#state")).to_have_text("Working")
    expect(page.locator("#problem")).to_be_hidden()


def test_files_finish_and_go_on(ui, monkeypatch):
    page, noca = ui
    task = begin(page, noca)
    noca.says(task, {"part_kind": "thinking", "content": "I should compare a few hotels. " * 20},
              {"part_kind": "tool-call", "tool_name": "browser", "args": {"command": "navigate", "url": "https://example.com"}})
    noca.event(task, "audit", event="tool_finished", tool="browser", result="Opened")
    noca.set(task, "succeeded", final="The plan is in Plan.docx.")
    expect(page.locator(".final")).to_contain_text("Finished")
    page.locator("details.thinking summary").click()
    expect(page.locator("details.thinking p")).to_be_visible()

    def fail(*_):
        raise RuntimeError("the file is damaged.")
    monkeypatch.setattr(vmlink, "preview_pdf", fail)
    button(page, "Preview").click()
    expect(page.locator("#preview")).to_contain_text("No preview: the file is damaged.")
    button(page, "Close").click()
    expect(page.locator("#preview")).to_be_hidden()
    write(page, "Add a day")
    expect(page.locator("#state")).to_have_text("Working")
    assert list(noca.tasks)[-1] == task + ".2"


def test_clear_one_chat_or_all_ended_chats_and_undo(ui):
    page, noca = ui
    for name in ("a", "b", "c"):
        noca.tasks[name] = (f"Chat {name}", "succeeded", "Done")
    noca.tasks["d"] = ("Chat d", "running", "")
    noca.publish()
    chats = page.locator("#threads button")
    expect(chats).to_have_count(4)
    chats.filter(has_text="Chat d").click()
    expect(page.locator("#stop")).to_be_visible()
    expect(page.locator("#clear")).to_be_hidden()
    chats.filter(has_text="Chat b").click()
    page.click("#clear")
    expect(chats).to_have_count(3)
    expect(page.locator("#title")).to_have_text("New chat")
    button(page, "Undo").click()
    expect(page.locator("#title")).to_have_text("Chat b")
    expect(chats).to_have_count(4)
    button(page, "Clear ended chats").click()
    expect(chats).to_have_count(1)
    expect(chats).to_contain_text("Chat d")
    page.reload()
    expect(chats).to_have_count(1)
    page.get_by_role("link", name="Settings").click()
    button(page, "Show cleared chats again").click()
    expect(page.locator("#restore-note")).to_have_text("They are in the list again.")
    page.get_by_role("link", name="← Back to the chat").click()
    expect(chats).to_have_count(4)


def test_settings_return_to_the_same_chat(ui):
    page, noca = ui
    begin(page, noca)
    page.get_by_role("link", name="Settings").click()
    page.get_by_role("link", name="← Back to the chat").click()
    expect(page.locator("#title")).to_have_text("Plan a trip")


def test_a_link_to_an_unknown_chat_opens_a_new_one(ui):
    page, _ = ui
    page.goto(f"{server.ORIGIN}/?thread=gone")
    expect(page.locator("#empty")).to_be_visible()
    expect(page.locator("#title")).to_have_text("New chat")


def test_everything_is_reachable_on_a_phone(ui):
    page, noca = ui
    page.set_viewport_size({"width": 375, "height": 740})
    page.click("#menu")
    expect(button(page, "New chat")).to_be_in_viewport()
    button(page, "New chat").click()
    expect(page.locator("#nav")).to_be_hidden()
    begin(page, noca, status="awaiting_input", ask={"approvals": [CLICK]})
    for name in ("Approve", "Stop", "Do this instead"):
        expect(button(page, name)).to_be_in_viewport()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_shows_a_lost_connection(ui):
    page, noca = ui
    begin(page, noca)
    page.context.set_offline(True)
    with noca.records.changed:
        noca.records.connected = False
        noca.records._bump()
    expect(page.locator("#state")).to_have_text(re.compile("not connected|Connection lost"))
    expect(page.locator("#stop")).to_be_hidden()
