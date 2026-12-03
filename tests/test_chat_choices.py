"""Options an Agent offers in a chat are numbered in the terminal, as buttons on the page."""

from __future__ import annotations

import ast
import contextlib
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentbench.cli.terminal_ui.choice_prompt import ask_choice
from agentbench.observe import chat as host
from agentbench.observe.choices import CLARIFICATION_TOOLS, Choice, clarification_choices, turn_settled

ROOT = Path(__file__).resolve().parents[1]
ARGS = {"question": "Which format?", "options": ["PDF", "Text", "PDF", "HTML"]}


def user(number):
    return {"source": "user", "extra": {"abb": {"evidence": [{"file": f"steps/{number:04d}/input.json"}]}}}


def call(name="ask_clarification", **arguments):
    return {"function_name": name, "arguments": arguments or ARGS}


def model(*calls, message=""):
    return {"source": "agent", "llm_call_count": 1, "tool_calls": list(calls), "message": message}


def document(*steps):
    return {"steps": list(steps)}


def test_options_belong_to_the_turn_whose_last_model_call_offered_them():
    result = {"source": "agent", "message": "1. PDF  2. Text"}  # Not a model call.
    found = clarification_choices(document(user(1), model(call()), result, user(2), result))
    assert found == {1: Choice("Which format?", ("PDF", "Text", "HTML"), "")}
    # A later model call in the same turn withdraws the offer.
    assert clarification_choices(document(user(1), model(call()), model(message="done"))) == {}
    # Steps before any mailbox turn are not chat turns.
    assert clarification_choices(document(model(call()))) == {}


@pytest.mark.parametrize("step", [
    model(call(), call("web_search", query="x")),  # The question is not the only call.
    model(call("other_tool")),
    model(call(question="Pick", options=["a"], fields=[{"name": "x"}])),  # A form, not options.
    model(call(question="Pick", options=[])),
    model(call(question="Pick", options=["a", " "])),
    model(call(question=" ", options=["a"])),
    model({"function_name": "ask_clarification", "arguments": "not a mapping"}),
])
def test_calls_that_are_not_a_plain_choice_offer_nothing(step):
    assert clarification_choices(document(user(1), step)) == {}


def test_context_is_kept_when_given_as_text():
    step = model(call(question="Pick", options=["a"], context="Two files match."))
    assert clarification_choices(document(user(1), step))[1].context == "Two files match."


def test_a_turn_is_settled_once_its_last_model_call_answers_or_offers_options():
    assert not turn_settled(document(user(1)), 1)  # No spans have arrived yet.
    assert not turn_settled(document(user(1), model(call("web_search", query="x"))), 1)
    assert turn_settled(document(user(1), model(call("web_search", query="x")), model(message="ok")), 1)
    assert turn_settled(document(user(1), model(call())), 1)
    assert not turn_settled(document(user(1), model(message="ok"), user(2)), 2)


def test_the_page_and_the_terminal_recognize_the_same_tools():
    source = (ROOT / "web/src/chat/chatModel.js").read_text(encoding="utf-8")
    listed = re.search(r"export const CLARIFICATION_TOOLS = (\[[^\]]*\]);", source).group(1)
    assert tuple(ast.literal_eval(listed)) == CLARIFICATION_TOOLS


def _ask(answers):
    answers, written = iter(answers), []
    choice = Choice("Which format?", ("PDF", "Text"), "Both exist.")
    return ask_choice(choice, read=lambda prompt: next(answers), write=written.append), written


def test_a_number_sends_its_option_and_other_text_is_sent_as_typed():
    assert _ask(["2"])[0] == "Text"
    assert _ask([" 1 "])[0] == "PDF"
    assert _ask(["Markdown, please"])[0] == "Markdown, please"
    assert _ask(["/exit"])[0] == "/exit"


def test_the_options_are_shown_and_an_unknown_number_asks_again():
    answer, written = _ask(["", "3", "1"])
    assert answer == "PDF"
    assert written[:4] == ["  Both exist.", "  Which format?", "    1) PDF", "    2) Text"]
    assert "There is no option 3; choose 1-2 or type an answer." in written


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        self.now += 1.0
        return self.now


def _session(tmp_path, *, otel):
    unit = tmp_path / "unit"
    unit.mkdir(parents=True)
    (unit / "agent.toml").write_text('agent_id = "demo"\n' + ('[otel]\nprofile = "python-auto"\n' if otel else ""),
                                     encoding="utf-8")
    session = host.ChatSession(SimpleNamespace(agent_id="demo", path=unit), output=tmp_path, environ={}, poll=0)
    session.directory, session.run = tmp_path, {"run_id": "r"}
    return session


def test_options_are_read_once_the_turns_trace_has_arrived(tmp_path):
    documents = iter([document(user(1)), document(user(1), model(call("web_search", query="x"))),
                      document(user(1), model(call("web_search", query="x")), model(call()))])
    previews = []

    def preview(directory, *, run):
        previews.append(run["status"])
        return next(documents), {}

    found = _session(tmp_path, otel=True).offered_choice(1, preview=preview, clock=Clock())
    assert found.options == ("PDF", "Text", "HTML") and previews == ["running"] * 3


def test_a_preview_that_meets_evidence_being_written_is_tried_again(tmp_path):
    outcomes = iter([ValueError("Source evidence changed during export"),
                     document(user(1), model(call()))])

    def preview(directory, *, run):
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome, {}

    assert _session(tmp_path, otel=False).offered_choice(1, preview=preview, clock=Clock()).question == "Which format?"

    def broken(directory, *, run):
        raise ValueError("still changing")

    with pytest.raises(ValueError, match="still changing"):
        _session(tmp_path / "b", otel=False).offered_choice(1, preview=broken, clock=Clock())


def test_waiting_for_the_trace_is_bounded_and_skipped_without_one(tmp_path):
    calls = []

    def preview(directory, *, run):
        calls.append(1)
        return document(user(1)), {}

    assert _session(tmp_path / "a", otel=True).offered_choice(1, preview=preview, settle=3, clock=Clock()) is None
    assert len(calls) == 3
    calls.clear()
    assert _session(tmp_path / "b", otel=False).offered_choice(1, preview=preview, clock=Clock()) is None
    assert len(calls) == 1


class FakeChat:
    # Nothing is staged before /start.
    prestart_target, sample, needs_material, staged = "/opt/agent/home", None, False, ()

    def missing_material(self):
        return None

    def __init__(self, agent, **options):
        self.turns, self.directory, self.sent = [], Path("chat-run"), []
        self.offers = {1: Choice("Which format?", ("PDF", "Text"))}

    def start(self):
        return self.directory

    def send(self, text):
        self.sent.append(text)
        self.turns.append({"turn": len(self.turns) + 1, "status": "succeeded"})
        return {"status": "succeeded", "output": f"reply {len(self.turns)}"}

    def offered_choice(self, number):
        if number == 3:
            raise RuntimeError("preview broke")
        return self.offers.get(number)

    def close(self, status, error):
        return {"status": status, "turns": self.turns, "atif": {"status": "skipped"}}


def test_chat_lets_the_user_pick_an_offered_option(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "record_paths", lambda directory: [])
    answers, written, sessions, labels = iter(["/start", "Make a report", "2", "next", "last"]), [], [], []

    @contextlib.contextmanager
    def waiting(label):
        labels.append(label)
        yield

    def factory(agent, **options):
        sessions.append(FakeChat(agent))
        return sessions[0]

    def read(prompt):
        try:
            return next(answers)
        except StopIteration:
            raise EOFError from None

    run = host.run_chat(SimpleNamespace(agent_id="demo"), output=tmp_path, environ={},
                        read=read, write=written.append,
                        session_factory=factory, choose=ask_choice, waiting=waiting)
    assert sessions[0].sent == ["Make a report", "Text", "next", "last"]
    # Each turn shows a waiting line while the Agent answers and while its options are read.
    assert labels == ["Waiting for demo", "Checking for options"] * 4
    assert "    2) Text" in written
    # A failed lookup is reported and the chat goes on with free text.
    assert "(Could not read offered options: RuntimeError: preview broke)" in written
    assert run["status"] == "succeeded"


def test_without_a_chooser_no_options_are_looked_up(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "record_paths", lambda directory: [])
    answers = iter(["/start", "hi", "/exit"])
    chats = []

    def factory(agent, **options):
        chats.append(FakeChat(agent))
        chats[0].offered_choice = lambda number: pytest.fail("looked up options")
        return chats[0]

    host.run_chat(SimpleNamespace(agent_id="demo"), output=tmp_path, environ={},
                  read=lambda prompt: next(answers), write=lambda text: None, session_factory=factory)
    assert chats[0].sent == ["hi"]
