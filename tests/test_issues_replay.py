"""Issue replay: scenario inputs are sent one at a time, stop at a failure, and the chat always ends."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentbench.experiment_setup.issues import replay


class Controller:
    """A chat that answers each turn after ``delay`` state polls.

    ``fail`` names an input whose turn fails; ``end_during`` names an input
    during which the chat is ended from outside, leaving its turn pending.
    """

    def __init__(self, delay=2, fail=None, end_during=None):
        self.delay, self.fail, self.end_during = delay, fail, end_during
        self.turns, self.phase, self.error = [], "ready", None
        self.waiting = 0
        self.ended = 0
        self.busy_at_submit = []

    def submit(self, value):
        self.busy_at_submit.append(self.phase)
        if self.phase != "ready":
            raise RuntimeError(f"The chat cannot accept a turn while it is {self.phase}")
        record = {"turn": len(self.turns) + 1, "input": value, "status": "pending"}
        self.turns.append(record)
        self.phase, self.waiting = "busy", self.delay
        return dict(record)

    def state(self):
        if self.phase == "busy":
            self.waiting -= 1
            current = self.turns[-1]
            if current["input"] == self.end_during:
                self.phase = "ending"
            elif self.waiting <= 0:
                if current["input"] == self.fail:
                    current.update(status="failed", error="boom")
                    self.phase, self.error = "stopped", "The Agent session is no longer usable"
                else:
                    current.update(status="succeeded", output="ok")
                    self.phase = "ready"
        return {"phase": self.phase, "error": self.error, "turns": [dict(turn) for turn in self.turns]}

    def end(self, *, wait=False):
        self.ended += 1
        self.phase = "ended"


def run(controller, inputs):
    said = []
    progress = replay.drive(controller, inputs, write=said.append, sleep=lambda seconds: None)
    return progress, said


def test_inputs_are_sent_in_order_each_after_the_previous_answer_then_the_chat_ends():
    controller = Controller(delay=3)
    progress, said = run(controller, ["one", "two", "three"])
    assert [turn["input"] for turn in controller.turns] == ["one", "two", "three"]
    # Every input was submitted to an idle chat, never while a turn was being answered.
    assert controller.busy_at_submit == ["ready", "ready", "ready"]
    assert [row["status"] for row in progress] == ["succeeded"] * 3
    assert replay.completed(progress) and controller.ended == 1
    assert said[0] == "Input 1/3: one"


def test_sending_stops_at_the_first_failed_turn_and_the_chat_still_ends():
    controller = Controller(fail="two")
    progress, said = run(controller, ["one", "two", "three"])
    assert [turn["input"] for turn in controller.turns] == ["one", "two"]
    assert [row["status"] for row in progress] == ["succeeded", "failed", "not_sent"]
    assert progress[1]["error"] == "boom" and not replay.completed(progress)
    assert controller.ended == 1
    assert "remaining inputs are not sent" in said[-1]


def test_chat_ended_from_outside_while_answering_counts_as_a_failed_input():
    controller = Controller(end_during="one")
    progress, _ = run(controller, ["one", "two"])
    assert [row["status"] for row in progress] == ["failed", "not_sent"]
    assert progress[0]["error"] == "The chat is ending"
    assert controller.ended == 1


def test_chat_that_is_not_ready_gets_no_input():
    controller = Controller()
    controller.phase = "stopped"
    progress, said = run(controller, ["one"])
    assert controller.turns == [] and progress[0]["status"] == "not_sent"
    assert controller.ended == 1 and "no longer accepts input" in said[0]


def test_chat_ends_even_when_sending_raises():
    controller = Controller()
    controller.state = lambda: (_ for _ in ()).throw(OSError("state unavailable"))
    with pytest.raises(OSError):
        replay.drive(controller, ["one"], write=lambda text: None, sleep=lambda seconds: None)
    assert controller.ended == 1


def test_record_saves_the_case_package_image_and_progress(tmp_path):
    case = SimpleNamespace(agent_id="demo", number="7", path=Path("unit/issues/7/case.json"), model="model-a",
                           data={"title": "A title", "scenario": ["one"]})
    progress = [{"index": 1, "input": "one", "status": "succeeded"}]
    path = replay.write_record(tmp_path, case, package={"sha256": "0" * 64}, image={"tag": "abb-issue/demo:1"},
                               model=None, progress=progress)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert path == tmp_path / "issue.json" and saved["schema"] == "abb.issue-run.v1"
    assert saved["target"] == "demo#7" and saved["case"]["title"] == "A title"
    assert saved["model"] == {"recorded": "model-a", "requested": None}
    assert saved["inputs"] == progress and saved["all_inputs_answered"] is True
