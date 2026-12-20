"""Logic of the NOCA UI that decides what runs without a person, what is readable, and what is drawn."""
import json

import pytest

from noca_ui import chat, vmlink
from noca_ui.records import Records, elements_of, entries_of


@pytest.mark.parametrize(("tool", "args", "looks"), [
    ("browser", {"command": "state"}, True),
    ("browser", {"command": "click", "index": 3}, False),
    ("browser", {"command": "navigate", "url": "https://example.com"}, False),
    ("computer", {"action": "screenshot"}, True),
    ("computer_action", {"actions": []}, False),
    ("terminal", {"command": "run", "shell_command": "ls"}, False),
    ("terminal", {"command": "read_file", "path": "/tmp/a"}, True),
    ("something_new", {"command": "state"}, False),
])
def test_only_looking_is_approved_without_a_person(tool, args, looks):
    assert chat.only_looks({"tool": tool, "args": args}) is looks


def test_finds_where_an_action_lands():
    point = {"space": "capture_px", "x": 30, "y": 11}
    assert vmlink.target_of("browser", {"command": "click", "index": 25}) == {"index": 25, "target_id": None}
    assert vmlink.target_of("computer_action", {"actions": [{"action": "click", "target": {"point": point}}]}) == {"point": point}
    assert vmlink.target_of("browser", {"command": "state"}) is None


@pytest.mark.parametrize("name", ["../x", "a/../../x", "/etc/passwd", "..", "a\nb"])
def test_rejects_file_names_outside_the_task_folder(name):
    with pytest.raises(ValueError):
        vmlink.file_path("t", name)


def test_accepts_normal_file_names():
    assert vmlink.file_path("t", "sub/My report..v2.docx").endswith("/t/sub/My report..v2.docx")


def test_request_is_shown_without_the_added_instructions():
    first = {"query": chat.build_query("Make slides", "t", None), "final": "Done", "status": "succeeded"}
    assert chat.request_of(first["query"]) == "Make slides"
    second = chat.build_query("Add a page", "t", first)
    assert chat.request_of(second) == "Add a page"
    assert "Its request was: Make slides" in second and second.endswith(chat.ORDER_HINT)


def test_names_page_elements():
    text = "[26]<a />\n\tAbout us\n|SHADOW(open)|[48]<input type=search placeholder=Find it value=x />\n[51]<div />\n\t[52]<div />"
    assert elements_of({"result": {"interactive_elements": text}}) == {26: "About us", 48: "Find it", 51: "", 52: ""}
    assert elements_of({"result": "Navigated"}) == {}


@pytest.fixture
def waiting(monkeypatch):
    records, calls = Records(), []
    ask = json.dumps({"approvals": [{"tool": "browser", "args": {"command": "click"}}]})
    records.apply({"type": "tasks", "tasks": [["t", "q", "awaiting_input", 1, None]], "asks": [["t", "r1", ask]]})
    monkeypatch.setattr(chat, "noca", lambda *a: calls.append(a))
    return chat.Chat(records), calls


def test_answer_resumes_the_task(waiting):
    talk, calls = waiting
    talk.answer("t", "r1", "approve", None)
    assert [c[0] for c in calls] == ["respond", "start"]


def test_an_old_question_cannot_be_approved(waiting):
    talk, calls = waiting
    with pytest.raises(RuntimeError):
        talk.answer("t", "r0", "approve", None)
    assert calls == []


def test_message_to_a_waiting_chat_is_a_correction(waiting):
    talk, calls = waiting
    assert talk.send("use blue", "t", "careful") == "t"
    assert calls[0][0] == "inject"


@pytest.mark.parametrize("status", ["running", "planning", "awaiting_input", "paused", "interrupted"])
def test_only_one_task_uses_the_desktop(waiting, status):
    talk, calls = waiting
    talk.records.apply({"type": "tasks", "tasks": [["t", "q", status, 1, None]], "asks": []})
    with pytest.raises(RuntimeError, match="“q” has not ended"):
        talk.send("another", None, "careful")
    assert calls == []


def ask_again(talk, request, reason=None, status="awaiting_input"):
    words = f"Recovery required ({reason}). Interrupted steps: s." if reason else "Which colour?"
    talk.records.apply({"type": "tasks", "tasks": [["t", "q", status, 1, None]], "asks": [["t", request, json.dumps({"question": words})]]})
    return talk.records.task("t")


def test_a_message_answers_a_question_in_words(waiting):
    talk, calls = waiting
    ask_again(talk, "r2")
    talk.send("red", "t", "careful")
    assert [c[0] for c in calls] == ["respond", "start"] and "red" in calls[0]


def test_a_correction_runs_a_task_that_waits(waiting):
    waiting[0].send("use blue", "t", "careful")
    assert [c[0] for c in waiting[1]] == ["inject", "start"]


def test_a_correction_does_not_start_a_running_task_again(waiting):
    talk, calls = waiting
    talk.records.apply({"type": "tasks", "tasks": [["t", "q", "running", 1, None]], "asks": []})
    talk.send("use blue", "t", "careful")
    assert [c[0] for c in calls] == ["inject"]


def test_the_same_answer_is_sent_again_only_when_the_page_moved_and_only_a_few_times(waiting):
    talk, calls = waiting
    ask_again(talk, "r2", "unresolved_action")
    assert talk.care(talk.records.task("t")) and calls == []  # A person has to look at this first.
    talk.answer("t", "r2", None, "go on")
    calls.clear()
    for n in range(5):
        talk.care(ask_again(talk, f"m{n}", "target_changed"))
    assert [c[0] for c in calls] == ["respond", "start"] * chat.RESENDS


def test_an_old_answer_is_not_used_for_another_kind_of_interruption(waiting):
    talk, calls = waiting
    ask_again(talk, "r2", "target_changed")
    talk.answer("t", "r2", None, "go on")
    calls.clear()
    talk.care(ask_again(talk, "r3", "unresolved_action"))
    assert calls == []


def test_never_ask_ends_when_it_is_unknown_what_happened(waiting):
    talk, calls = waiting
    talk.set_mode("t", "none")
    talk.care(ask_again(talk, "r2", "unresolved_action"))
    assert talk.view(talk.records.task("t"))["mode"] == "careful" and calls == []


def test_the_permission_decides_what_is_approved_without_a_person(waiting):
    talk, calls = waiting
    task = talk.records.task("t")
    for mode in ("all", "careful"):
        talk.set_mode("t", mode)
        assert not talk.care(task) and calls == []
    talk.set_mode("t", "none")
    assert talk.care(task) and [c[0] for c in calls] == ["respond", "start"]


def test_permissions_survive_a_restart(waiting):
    waiting[0].set_mode("t", "careful")
    again = chat.Chat(waiting[0].records)
    assert again.view(waiting[0].records.task("t"))["mode"] == "careful"


def test_says_when_the_same_approval_is_asked_again(waiting):
    talk, _ = waiting
    ask = json.dumps({"approvals": [{"tool": "browser", "call_id": "c1", "args": {"command": "click"}}]})
    for request, again in (("r5", False), ("r6", True)):
        talk.records.apply({"type": "tasks", "tasks": [["t", "q", "awaiting_input", 1, None]], "asks": [["t", request, ask]]})
        assert talk.view(talk.records.task("t"))["again"] is again
        talk.answer("t", request, "approve", None)


def test_stopping_shows_until_it_ended_and_can_be_tried_again_after_a_failure(waiting, monkeypatch):
    talk, _ = waiting
    talk.stop("t")
    assert talk.view(talk.records.task("t"))["working"] == "stopping"
    talk.records.apply({"type": "tasks", "tasks": [["t", "q", "stopped", 1, None]], "asks": []})
    assert talk.view(talk.records.task("t"))["working"] == ""

    def refuse(*_):
        raise RuntimeError("no connection")
    monkeypatch.setattr(chat, "noca", refuse)
    talk.records.apply({"type": "tasks", "tasks": [["t", "q", "running", 1, None]], "asks": []})
    with pytest.raises(RuntimeError):
        talk.stop("t")
    assert talk.view(talk.records.task("t"))["working"] == ""


def test_explains_errors_from_noca():
    assert "already ended" in chat.plain(RuntimeError('{"code": "terminal_task"}'))
    assert chat.plain(RuntimeError("something new")) == "something new"


def test_shows_what_the_person_wrote():
    assert entries_of("person", {"message": "use blue\n" + chat.ORDER_HINT})[0]["text"] == "use blue"
    assert entries_of("person", {"question": "Which?", "answer": "red"})[0]["kind"] == "you"
    assert entries_of("person", {"approvals": [], "decision": "approve"}) == []


def test_answering_a_chat_that_just_ended_is_not_an_error(waiting, monkeypatch):
    talk, calls = waiting

    def fake(*args):
        calls.append(args)
        if args[0] == "start":
            raise RuntimeError('agent failed to start: {"code": "terminal_task"}')
    monkeypatch.setattr(chat, "noca", fake)
    talk.answer("t", "r1", "approve", None)
    assert len(calls) == 2


def test_an_answer_survives_a_slow_resume(waiting, monkeypatch):
    talk, calls = waiting
    monkeypatch.setattr(chat.time, "sleep", lambda _: None)
    monkeypatch.setattr(talk, "_moves", lambda _: False)
    replies = iter([None, RuntimeError("events: exit status 124:"), RuntimeError("runner_active"), None])

    def fake(*args):
        calls.append(args)
        if error := next(replies):
            raise error
    monkeypatch.setattr(chat, "noca", fake)
    talk.answer("t", "r1", "approve", None)
    assert [c[0] for c in calls] == ["respond", "start", "start", "start"]


def test_starting_is_not_repeated_when_the_task_may_exist(monkeypatch):
    calls = []

    def fake(*args):
        calls.append(args)
        raise RuntimeError("run: exit status 124:")
    monkeypatch.setattr(chat, "noca", fake)
    with pytest.raises(RuntimeError):
        chat.start("--task-id", "t")
    assert len(calls) == 1


def test_a_chat_is_not_restarted_before_its_tasks_are_known():
    with pytest.raises(RuntimeError, match="Still connecting"):
        chat.Chat(Records()).send("more", "t", "careful")


def test_a_message_after_the_end_starts_the_next_part(waiting):
    talk, calls = waiting
    talk.records.apply({"type": "tasks", "tasks": [["t", "q", "succeeded", 1, '{"conclusion": "Done"}']], "asks": []})
    assert talk.send("more", "t", "none") == "t.2"
    assert calls[0][:3] == ("start", "--task-id", "t.2") and "--approve-tools" in calls[0]


def test_only_ended_chats_can_be_cleared_and_they_can_come_back(waiting):
    talk, calls = waiting
    with pytest.raises(RuntimeError, match="Stop it first"):
        talk.clear({"t"})
    talk.records.apply({"type": "tasks", "tasks": [["t", "q", "stopped", 1, None]], "asks": []})
    talk.clear({"t"})
    assert "t" in chat.Chat(talk.records).cleared and calls == []
    talk.restore(None)
    assert not chat.Chat(talk.records).cleared
