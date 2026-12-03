"""agentbench issues: registration, argument errors and the replay through a chat controller."""
import argparse
import json
from types import SimpleNamespace

import pytest

from agentbench.cli.features import FEATURES
from agentbench.cli.features import chat as chat_feature
from agentbench.cli.features import issues as feature


def parse(*argv):
    parser = argparse.ArgumentParser()
    feature.configure_parser(parser)
    return parser.parse_args(argv)


def registry(tmp_path, scenario=("one", "two")):
    unit = tmp_path / "resources/agents/01-demo/issues/7"
    unit.mkdir(parents=True)
    (unit / "case.json").write_text(json.dumps({"title": "A title", "type": "rebuild", "model": "model-a",
                                                "scenario": list(scenario), "huggingface_url": None}),
                                    encoding="utf-8")
    path = tmp_path / "resources/registry.toml"
    path.write_text('schema_version = "defuzex-bench.registry.v1"\n[[agents]]\nagent_id = "demo"\n'
                    'path = "resources/agents/01-demo"\nframework = "acp"\n', encoding="utf-8")
    return path


class Controller:
    """A chat controller whose turns are answered as soon as they are submitted."""

    created = []

    def __init__(self, agent, *, output, environ, timeout=None):
        self.agent, self.output, self.environ, self.timeout = agent, output, environ, timeout
        self.turns, self.phase, self.run, self.directory = [], "starting", None, None
        self.fail = None
        self.ended = SimpleNamespace(wait=lambda seconds=None: self.phase == "ended",
                                     is_set=lambda: self.phase == "ended")
        Controller.created.append(self)

    def start(self):
        self.directory = self.output / "run-1"
        self.directory.mkdir(parents=True)
        self.phase = "ready"
        return self.directory

    def submit(self, value):
        failed = value == self.fail
        record = {"turn": len(self.turns) + 1, "input": value,
                  "status": "failed" if failed else "succeeded", **({"error": "boom"} if failed else {})}
        self.turns.append(record)
        self.phase = "stopped" if failed else "ready"
        return dict(record)

    def state(self):
        return {"phase": self.phase, "error": None, "turns": [dict(turn) for turn in self.turns]}

    def end(self, *, wait=False):
        self.phase, self.run = "ended", {"status": "succeeded"}


@pytest.fixture
def fakes(tmp_path, monkeypatch):
    """Replace package preparation, Agent resolution and the chat with in-memory fakes."""
    from agentbench.observe import catalog, chat, chat_view
    Controller.created = []
    bundle = {"agent_id": "demo-7", "image": {"tag": "abb-issue/demo:1", "archive": "images/demo-1.tar",
                                              "archive_sha256": "0" * 64}}
    monkeypatch.setattr(feature, "prepare", lambda case, experiments, **kw: (tmp_path / "pkg/registry.toml",
                                                                             bundle, "present"))
    monkeypatch.setattr(catalog, "enabled_agents", lambda path: [{"agent_id": "demo-7"}])
    monkeypatch.setattr(catalog, "resolve_agent", lambda record, path: SimpleNamespace(agent_id=record["agent_id"]))
    monkeypatch.setattr(chat_view, "ChatController", Controller)
    monkeypatch.setattr(chat, "report", lambda run, directory, write=print: None)
    monkeypatch.setattr(feature, "load_project_environment", lambda path: None)
    return tmp_path


def test_issues_is_a_registered_command():
    assert "issues" in [item.name for item in FEATURES]


def test_an_action_is_required(capsys):
    with pytest.raises(SystemExit):
        parse("demo#7")
    assert "--run" in capsys.readouterr().err


def test_malformed_target_fails_without_starting_anything(tmp_path, capsys):
    arguments = parse("demo", "--run", "--no-view", "--registry", str(registry(tmp_path)))
    assert feature.execute(arguments) == 1
    assert "<agent_id>#<number>" in capsys.readouterr().out


def test_headless_run_sends_the_scenario_and_writes_the_issue_record(fakes, capsys):
    arguments = parse("demo#7", "--run", "--no-view", "--registry", str(registry(fakes)),
                      "--output", str(fakes / "out"), "--model", "model-b")
    assert feature.execute(arguments) == 0
    controller = Controller.created[0]
    assert controller.agent.agent_id == "demo-7"
    assert controller.environ["ABB_MODEL"] == "model-b"
    # Records go under <output>/<agent>/<number>/, in the run directory the chat created.
    assert controller.directory == fakes / "out/demo/7/run-1"
    assert [turn["input"] for turn in controller.turns] == ["one", "two"]
    record = json.loads((controller.directory / "issue.json").read_text(encoding="utf-8"))
    assert record["target"] == "demo#7" and record["all_inputs_answered"] is True
    assert record["image"]["source"] == "present" and record["package"]["agent_id"] == "demo-7"
    assert record["model"] == {"recorded": "model-a", "requested": "model-b"}
    printed = capsys.readouterr().out
    assert "Recorded model: model-a; this run uses model-b." in printed


def test_run_with_a_failed_input_returns_failure(fakes, monkeypatch):
    original = Controller.start

    def start(self):
        self.fail = "one"
        return original(self)

    monkeypatch.setattr(Controller, "start", start)
    arguments = parse("demo#7", "--run", "--no-view", "--registry", str(registry(fakes)),
                      "--output", str(fakes / "out"))
    assert feature.execute(arguments) == 1
    controller = Controller.created[0]
    assert [turn["input"] for turn in controller.turns] == ["one"]
    record = json.loads((controller.directory / "issue.json").read_text(encoding="utf-8"))
    assert [row["status"] for row in record["inputs"]] == ["failed", "not_sent"]


def test_page_run_drives_the_same_controller_the_page_serves(fakes, monkeypatch):
    from agentbench.cli.viewer import chat as viewer, server
    served = []
    stopper = SimpleNamespace(shutdown=lambda: None, server_close=lambda: None)
    monkeypatch.setattr(server, "require_viewer_assets", lambda: None)
    monkeypatch.setattr(viewer, "start_chat_viewer",
                        lambda controller, host, port: (served.append(controller) or stopper, "http://page"))

    def stop(seconds):
        raise KeyboardInterrupt

    # The page normally stays open until Ctrl+C; stop it as soon as the replay is done.
    monkeypatch.setattr(chat_feature.time, "sleep", stop)
    arguments = parse("demo#7", "--run", "--no-open", "--registry", str(registry(fakes)),
                      "--output", str(fakes / "out"))
    assert feature.execute(arguments) == 0
    controller = Controller.created[0]
    assert served == [controller]
    assert [turn["input"] for turn in controller.turns] == ["one", "two"]
    assert (controller.directory / "issue.json").is_file()


def test_chat_page_without_a_driver_sends_nothing(fakes, monkeypatch):
    from agentbench.cli.viewer import chat as viewer
    stopper = SimpleNamespace(shutdown=lambda: None, server_close=lambda: None)
    monkeypatch.setattr(viewer, "start_chat_viewer", lambda controller, host, port: (stopper, "http://page"))
    # No driver: the user ends the chat from the page. Simulate that on the first wait.
    original = Controller.__init__

    def init(self, *args, **kwargs):
        original(self, *args, **kwargs)
        self.ended = SimpleNamespace(wait=lambda seconds=None: self.end() or True, is_set=lambda: True)

    monkeypatch.setattr(Controller, "__init__", init)
    monkeypatch.setattr(chat_feature.time, "sleep", lambda seconds: (_ for _ in ()).throw(KeyboardInterrupt))
    arguments = SimpleNamespace(output=fakes / "out", timeout=None, host="127.0.0.1", port=0, no_open=True)
    assert chat_feature.chat_in_page(SimpleNamespace(agent_id="demo"), arguments, {}) == 0
    assert Controller.created[0].turns == []


def test_run_and_chat_cannot_be_combined(capsys):
    with pytest.raises(SystemExit):
        parse("demo#7", "--run", "--chat")
    assert "not allowed with argument" in capsys.readouterr().err


def test_chat_in_the_page_prepares_the_environment_and_sends_nothing(fakes, monkeypatch, capsys):
    from agentbench.cli.viewer import chat as viewer, server
    stopper = SimpleNamespace(shutdown=lambda: None, server_close=lambda: None)
    monkeypatch.setattr(server, "require_viewer_assets", lambda: None)
    monkeypatch.setattr(viewer, "start_chat_viewer", lambda controller, host, port: (stopper, "http://page"))
    # The user ends the chat from the page; simulate that on the first wait.
    original = Controller.__init__

    def init(self, *args, **kwargs):
        original(self, *args, **kwargs)
        self.ended = SimpleNamespace(wait=lambda seconds=None: self.end() or True, is_set=lambda: True)

    monkeypatch.setattr(Controller, "__init__", init)
    monkeypatch.setattr(chat_feature.time, "sleep", lambda seconds: (_ for _ in ()).throw(KeyboardInterrupt))
    arguments = parse("demo#7", "--chat", "--no-open", "--registry", str(registry(fakes)),
                      "--output", str(fakes / "out"))
    assert feature.execute(arguments) == 0
    controller = Controller.created[0]
    assert controller.agent.agent_id == "demo-7" and controller.turns == []
    record = json.loads((controller.directory / "issue.json").read_text(encoding="utf-8"))
    assert record["mode"] == "chat" and record["inputs"] == [] and record["all_inputs_answered"] is None
    assert record["image"]["source"] == "present"
    printed = capsys.readouterr().out
    # The recorded scenario is shown for reference, and the page is driven by the user.
    assert "  1. one" in printed and "  2. two" in printed
    assert "Chat in the page" in printed and "sent automatically" not in printed


def test_chat_in_the_terminal_uses_the_terminal_chat_and_records_the_issue(fakes, monkeypatch):
    from agentbench.observe import chat as host
    seen = {}

    class Session:
        def __init__(self, agent, *, output, environ, timeout=None):
            self.agent, self.output = agent, output
            self.directory = None

        def start(self):
            self.directory = self.output / "run-1"
            self.directory.mkdir(parents=True)
            return self.directory

    def run_chat(agent, *, output, environ, timeout, session_factory, choose, waiting, prepare_first):
        session = session_factory(agent, output=output, environ=environ, timeout=timeout)
        session.start()
        seen.update(agent=agent.agent_id, directory=session.directory, prepare_first=prepare_first)
        return {"status": "succeeded"}

    monkeypatch.setattr(host, "ChatSession", Session)
    monkeypatch.setattr(host, "run_chat", run_chat)
    arguments = parse("demo#7", "--chat", "--no-view", "--registry", str(registry(fakes)),
                      "--output", str(fakes / "out"))
    assert feature.execute(arguments) == 0
    assert seen["agent"] == "demo-7" and seen["directory"] == fakes / "out/demo/7/run-1"
    # An issue's package fixes its environment: the Agent starts without the /start step.
    assert seen["prepare_first"] is False
    record = json.loads((seen["directory"] / "issue.json").read_text(encoding="utf-8"))
    assert record["mode"] == "chat" and record["target"] == "demo#7"
    assert Controller.created == []
