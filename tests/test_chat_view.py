"""agentbench chat --view: page controller, chat API and trajectory marks."""
import http.client
import io
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentbench.observe.chat_view import ChatController
from agentbench.trajectory.atif import marks
from agentbench.trajectory.atif.slim import slim


def document():
    return {"schema_version": "ATIF-v1.8", "session_id": "run-1", "trajectory_id": "root",
            "agent": {"name": "demo", "version": "1"},
            "steps": [{"step_id": 1, "source": "user", "message": "hi",
                       "extra": {"abb": {"evidence": [{"file": "steps/0001/input.json", "line": None}]}}},
                      {"step_id": 2, "source": "agent", "message": "hello",
                       "extra": {"abb": {"evidence": [{"file": "otel/spans.jsonl", "line": 3}]}}}],
            "extra": {"abb": {"source": "acp_otel"}}}


def saved(tmp_path):
    (tmp_path / "trajectory.atif.json").write_text(json.dumps(document()), encoding="utf-8")
    return lambda: json.loads((tmp_path / "trajectory.atif.json").read_text(encoding="utf-8"))


def test_a_mark_is_written_straight_into_the_saved_trajectory(tmp_path):
    pytest.importorskip("harbor")
    read = saved(tmp_path)
    first, digest = marks.add(tmp_path, "root", 2, "  claimed a file it never read  ")
    second, _ = marks.add(tmp_path, "root", 2, "second look")
    stored = read()["steps"][1]["extra"]["abb"]
    assert stored["marks"] == [{"reason": "claimed a file it never read", "created_at": first["created_at"]},
                               {"reason": "second look", "created_at": second["created_at"]}]
    assert stored["evidence"] == [{"file": "otel/spans.jsonl", "line": 3}]
    assert not (tmp_path / "marks.json").exists()
    import hashlib
    assert len(digest) == 64
    # The stored key has an explicit storage rule.
    assert slim(read())["steps"][1]["extra"]["abb"]["marks"][0]["reason"] == "claimed a file it never read"
    digest = marks.remove(tmp_path, "root", 2, first["created_at"])
    assert [m["reason"] for m in read()["steps"][1]["extra"]["abb"]["marks"]] == ["second look"]
    assert digest == hashlib.sha256((tmp_path / "trajectory.atif.json").read_bytes()).hexdigest()
    marks.remove(tmp_path, "root", 2, second["created_at"])
    assert "marks" not in read()["steps"][1]["extra"]["abb"]


def test_marks_reject_unknown_steps_missing_reasons_and_unsaved_trajectories(tmp_path):
    pytest.importorskip("harbor")
    with pytest.raises(FileNotFoundError):
        marks.add(tmp_path, "root", 1, "no file yet")
    read = saved(tmp_path)
    with pytest.raises(KeyError):
        marks.add(tmp_path, "root", 9, "no such step")
    with pytest.raises(KeyError):
        marks.add(tmp_path, "child", 1, "no such trajectory")
    with pytest.raises(ValueError):
        marks.add(tmp_path, "root", 1, "   ")
    with pytest.raises(KeyError):
        marks.remove(tmp_path, "root", 1, "2026-01-01T00:00:00+00:00")
    assert read() == document()


def test_a_mark_on_a_step_without_extra_leaves_it_clean_after_removal(tmp_path):
    pytest.importorskip("harbor")
    base = document()
    del base["steps"][0]["extra"]
    (tmp_path / "trajectory.atif.json").write_text(json.dumps(base), encoding="utf-8")
    mark, _ = marks.add(tmp_path, "root", 1, "greeting only")
    marks.remove(tmp_path, "root", 1, mark["created_at"])
    assert "extra" not in json.loads((tmp_path / "trajectory.atif.json").read_text(encoding="utf-8"))["steps"][0]


class FakeChat:
    """A ChatSession double whose turns finish when the test releases them."""

    def __init__(self, agent, *, output, environ, timeout=None):
        self.output = Path(output)
        self.directory = None
        self.run = None
        self.release = threading.Event()
        self.closed = None

    def start(self):
        self.directory = self.output / "run-1"
        (self.directory / "steps").mkdir(parents=True)
        self.run = {"run_id": "run-1", "status": "running", "turns": []}
        return self.directory

    def send(self, value):
        self.release.wait(5)
        number = len(self.run["turns"]) + 1
        folder = self.directory / "steps" / f"{number:04d}"
        folder.mkdir()
        result = {"status": "succeeded", "output": f"echo {value}"}
        (folder / "result.json").write_text(json.dumps(result), encoding="utf-8")
        (folder / "input.json").write_text(json.dumps({"input_id": f"{number:04d}", "payload": value}), encoding="utf-8")
        self.run["turns"].append({"turn": number, "status": "succeeded"})
        return result

    def close(self, status="succeeded", error=None):
        self.closed = status
        (self.directory / "trajectory.atif.json").write_text(json.dumps(document()), encoding="utf-8")
        (self.directory / "run.json").write_text("{}", encoding="utf-8")
        self.run.update(status=status, atif={"status": "complete", "steps": 2, "sha256": "old"})
        return self.run


def controller(tmp_path, preview=None):
    agent = SimpleNamespace(agent_id="demo", path=tmp_path)
    chat = ChatController(agent, output=tmp_path / "results", environ={}, session_factory=FakeChat,
                          preview=preview or (lambda directory, run: (document(), {"status": "partial"})))
    chat.start()
    return chat


def wait_for(predicate):
    for _ in range(200):
        if predicate():
            return
        threading.Event().wait(0.02)
    raise AssertionError("condition not reached")


def test_controller_answers_one_turn_at_a_time(tmp_path):
    chat = controller(tmp_path)
    assert chat.trajectory()["status"] == "pending"
    chat.submit("hi")
    assert chat.state()["phase"] == "busy"
    with pytest.raises(RuntimeError, match="busy"):
        chat.submit("again")
    with pytest.raises(ValueError):
        controller(tmp_path / "other").submit("  ")
    chat.chat.release.set()
    wait_for(lambda: chat.state()["phase"] == "ready")
    turn = chat.state()["turns"][0]
    assert turn["status"] == "succeeded" and turn["output"] == "echo hi" and turn["answered_at"]
    assert chat.raw(1)["result"]["output"] == "echo hi"
    preview = chat.trajectory()
    assert preview["saved"] is False and preview["status"] == "partial"
    with pytest.raises(RuntimeError, match="chat has ended"):
        chat.mark("root", 2, "too early: the trajectory is not saved yet")


def test_live_preview_refreshes_when_only_late_model_evidence_changes(tmp_path):
    calls = []

    def preview(directory, run):
        calls.append(directory)
        return document(), {"status": "partial"}

    chat = controller(tmp_path, preview)
    chat.chat.release.set()
    chat.submit("delegate")
    wait_for(lambda: chat.state()["phase"] == "ready")
    network = chat.directory / "logs" / "network.jsonl"
    network.parent.mkdir(exist_ok=True)
    network.touch()
    chat.trajectory()
    chat.trajectory()
    assert len(calls) == 1
    network.write_text('{"event":"llm_response"}\n', encoding="utf-8")
    chat.trajectory()
    assert len(calls) == 2


def test_after_the_chat_ends_marks_edit_the_saved_trajectory(tmp_path):
    pytest.importorskip("harbor")
    chat = controller(tmp_path)
    chat.chat.release.set()
    chat.submit("hi")
    wait_for(lambda: chat.state()["phase"] == "ready")
    chat.end(wait=True)
    state = chat.state()
    assert state["phase"] == "ended" and chat.chat.closed == "succeeded"
    # The page names the trajectory and the run directory; it lists no other record.
    assert state["trajectory_path"] == str(chat.directory / "trajectory.atif.json") and "records" not in state
    assert state["directory"] == str(chat.directory)
    saved = chat.trajectory()
    assert saved["saved"] is True
    mark = chat.mark("root", 1, "greeting only")
    stored = json.loads((chat.directory / "trajectory.atif.json").read_text(encoding="utf-8"))
    assert stored["steps"][0]["extra"]["abb"]["marks"] == [mark]
    import hashlib
    run = json.loads((chat.directory / "run.json").read_text(encoding="utf-8"))
    assert run["atif"]["sha256"] == hashlib.sha256((chat.directory / "trajectory.atif.json").read_bytes()).hexdigest()
    assert chat.trajectory()["document"]["steps"][0]["extra"]["abb"]["marks"] == [mark]
    chat.unmark("root", 1, mark["created_at"])
    stored = json.loads((chat.directory / "trajectory.atif.json").read_text(encoding="utf-8"))
    assert "marks" not in stored["steps"][0]["extra"]["abb"]
    assert not (chat.directory / "marks.json").exists()


def test_ending_while_the_agent_answers_records_an_interruption(tmp_path):
    chat = controller(tmp_path)
    chat.submit("hi")
    chat.end(wait=True)
    assert chat.chat.closed == "interrupted"
    chat.chat.release.set()


@pytest.fixture
def server(tmp_path, monkeypatch):
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<html><head></head><body></body></html>", encoding="utf-8")
    from agentbench.cli.viewer import chat as viewer
    from agentbench.cli.viewer.server import ViewerHTTPServer
    monkeypatch.setattr(viewer, "WEB_ROOT", web)
    chat = controller(tmp_path)
    chat.chat.release.set()
    instance = ViewerHTTPServer(("127.0.0.1", 0), viewer.build_chat_handler(chat, "secret-token"))
    threading.Thread(target=instance.serve_forever, daemon=True).start()
    yield instance.server_port, chat
    instance.shutdown()
    instance.server_close()


def request(port, method, path, body=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    data = json.dumps(body).encode() if body is not None else None
    base = {"Content-Type": "application/json", **({"Content-Length": str(len(data))} if data else {})}
    connection.request(method, path, body=data, headers={**base, **(headers or {})})
    response = connection.getresponse()
    payload = response.read().decode("utf-8")
    connection.close()
    return response.status, payload


def test_chat_api_serves_the_page_and_requires_the_token_for_commands(server):
    port, chat = server
    origin = {"Origin": f"http://127.0.0.1:{port}"}
    status, html = request(port, "GET", "/chat/")
    assert status == 200 and 'name="abb-chat-api" content="/api/chat"' in html and "secret-token" in html
    status, body = request(port, "GET", "/api/chat/state")
    assert status == 200 and json.loads(body)["phase"] == "ready"
    assert request(port, "POST", "/api/chat/turns", {"input": "hi"}, origin)[0] == 403
    assert request(port, "POST", "/api/chat/turns", {"input": "hi"},
                   {"Origin": "http://evil.example", "X-ABB-Control-Token": "secret-token"})[0] == 403
    status, body = request(port, "POST", "/api/chat/turns", {"input": "hi"}, {**origin, "X-ABB-Control-Token": "secret-token"})
    assert status == 202 and json.loads(body)["turn"] == 1
    wait_for(lambda: chat.state()["phase"] == "ready")
    status, body = request(port, "GET", "/api/chat/turns/1/raw")
    assert status == 200 and json.loads(body)["result"]["output"] == "echo hi"
    assert request(port, "GET", "/api/chat/turns/9/raw")[0] == 404
    command = {**origin, "X-ABB-Control-Token": "secret-token"}
    # Marks edit the saved trajectory, which exists only after the chat ends.
    assert request(port, "POST", "/api/chat/marks", {"trajectory_id": "root", "step_id": 1, "reason": "x"}, command)[0] == 409
    status, _ = request(port, "POST", "/api/chat/end", {}, command)
    assert status == 202
    chat.ended.wait(5)
    assert json.loads(request(port, "GET", "/api/chat/state")[1])["phase"] == "ended"
    pytest.importorskip("harbor")
    assert request(port, "POST", "/api/chat/marks", {"trajectory_id": "root", "step_id": 1, "reason": ""}, command)[0] == 400
    assert request(port, "POST", "/api/chat/marks", {"trajectory_id": "root", "step_id": 99, "reason": "x"}, command)[0] == 404
    status, body = request(port, "POST", "/api/chat/marks", {"trajectory_id": "root", "step_id": 1, "reason": "greeting"}, command)
    assert status == 201
    created = json.loads(body)["created_at"]
    stored = json.loads((chat.directory / "trajectory.atif.json").read_text(encoding="utf-8"))
    assert stored["steps"][0]["extra"]["abb"]["marks"][0]["reason"] == "greeting"
    assert request(port, "POST", "/api/chat/marks/delete",
                   {"trajectory_id": "root", "step_id": 1, "created_at": created}, command)[0] == 200


def test_chat_view_flag_is_available():
    import argparse
    from agentbench.cli.features.chat import configure_parser
    parser = argparse.ArgumentParser()
    configure_parser(parser)
    args = parser.parse_args(["openclaw", "--view", "--port", "0"])
    assert args.view and args.port == 0


# -- before the Agent starts ---------------------------------------------------

class PreparingChat(FakeChat):
    """A session double that stages paths like ChatSession, without Docker."""

    prestart_target = "/work"
    needs_material = True

    def __init__(self, agent, **kwargs):
        super().__init__(agent, **kwargs)
        self.staged, self.started_with = [], None
        self.sample = Path(agent.path) / "sample"

    def stage(self, source, directory=None):
        item = SimpleNamespace(source=Path(source), spread=False, label=None,
                               target=f"/opt/agent/home/{directory}" if directory else None)
        self.staged.append(item)
        return item

    def stage_sample(self):
        item = SimpleNamespace(source=self.sample, spread=True, label="sample", target=None)
        self.staged.append(item)
        return item

    def unstage(self, item):
        self.staged.remove(item)

    def missing_material(self):
        return None if self.staged else "needs files"

    def start(self):
        # The host copies must still be there when the container is created.
        self.started_with = [item.source.exists() for item in self.staged]
        return super().start()

    def close(self, status="succeeded", error=None):
        return super().close(status, error) if self.run is not None else None


def preparing(tmp_path):
    (tmp_path / "sample").mkdir()
    (tmp_path / "sample/app.py").write_text("print(1)", encoding="utf-8")
    return ChatController(SimpleNamespace(agent_id="demo", path=tmp_path), output=tmp_path / "results", environ={},
                          session_factory=PreparingChat, preview=lambda directory, run: (document(), {}))


def test_the_page_opens_before_the_agent_and_start_needs_the_required_files(tmp_path):
    chat = preparing(tmp_path)
    state = chat.state()
    assert state["phase"] == "preparing" and state["run_id"] is None
    assert state["prepare"] == {"target": "/work", "needs_material": True, "sample": "sample", "staged": []}
    with pytest.raises(RuntimeError, match="needs workspace files"):
        chat.launch()
    with pytest.raises(RuntimeError):
        chat.submit("hello")
    assert chat.phase == "preparing" and chat.chat.directory is None


def test_files_sent_before_the_start_are_held_then_present_when_the_agent_starts(tmp_path):
    chat = preparing(tmp_path)
    chat.upload("abcdef12", "notes.txt", io.BytesIO(b"hello"), 5)
    entry = chat.commit("abcdef12")
    assert entry["staged"] and entry["path"] == "/work/notes.txt" and (entry["files"], entry["bytes"]) == (1, 5)
    chat.upload("abcdef34", "data.csv", io.BytesIO(b"x"), 1)
    assert chat.commit("abcdef34", "dataset")["path"] == "/opt/agent/home/dataset/data.csv"
    sample = chat.use_sample()
    assert sample["label"] == "sample" and sample["path"] == "/work"
    removed = chat.chat.staged[1].source
    chat.unstage(chat.state()["prepare"]["staged"][1]["id"])
    assert not removed.exists()
    assert [item["name"] for item in chat.state()["prepare"]["staged"]] == ["notes.txt", "sample"]
    held = chat.chat.staged[0].source
    chat.launch()
    wait_for(lambda: chat.phase == "ready")
    assert chat.chat.started_with == [True, True]
    assert not held.exists() and chat.state()["prepare"] is None
    with pytest.raises(RuntimeError):
        chat.use_sample()


def test_ending_before_the_start_runs_nothing(tmp_path):
    chat = preparing(tmp_path)
    chat.upload("abcdef12", "notes.txt", io.BytesIO(b"hello"), 5)
    chat.commit("abcdef12")
    held = chat.chat.staged[0].source
    chat.end(wait=True)
    state = chat.state()
    assert state["phase"] == "ended" and state["result"]["status"] == "not_started"
    assert state["directory"] is None and not held.exists()
    assert chat.trajectory() == {"status": "pending", "steps": 0}


def test_a_failed_start_stops_the_chat_and_ends_as_failed(tmp_path):
    chat = preparing(tmp_path)
    chat.use_sample()
    chat.chat.start = lambda: (_ for _ in ()).throw(ValueError("no image"))
    chat.launch()
    wait_for(lambda: chat.phase == "stopped")
    assert chat.error == "ValueError: no image"
    chat.end(wait=True)
    assert chat.run == {"status": "failed", "error": "ValueError: no image"}


# -- files of the Agent container -----------------------------------------------

def test_the_working_directory_and_the_added_files_folder_are_recorded_and_served(tmp_path, server):
    from agentbench.observe.replay import ARCHIVES
    from agentbench.runtime.agentcontainer.chat import recorded_folders
    from agentbench.runtime.replay_lifecycle import FolderRecordings
    assert recorded_folders({"evaluation": {"workspace": {"path": "/home/agent/workspace"}}}) == [
        ("replay", "/home/agent/workspace"), ("replay-added", "/opt/agent/home")]
    assert recorded_folders({"adapter": {"cwd": "/workspace"}})[0] == ("replay", "/workspace")
    # Neither declared: the working directory is the Agent's own source tree, which is not recorded.
    assert recorded_folders({}) == [("replay-added", "/opt/agent/home")]
    assert recorded_folders({"adapter": {"cwd": "/opt/agent"}}) == [("replay", "/opt/agent")]

    port, chat = server
    run, workspace, added = chat.directory, tmp_path / "workspace", tmp_path / "added"
    workspace.mkdir()
    (workspace / "orders.py").write_text("total = 0", encoding="utf-8")
    recordings = FolderRecordings([(ARCHIVES["workspace"], workspace), (ARCHIVES["added"], added)], run,
                                  secrets=("s3cret-value",))
    recordings.start_pending()
    assert recordings.directories() == [run / "replay"]
    # The added-files folder appears with the first added file and is recorded from then on.
    added.mkdir()
    (added / "notes.txt").write_text("key s3cret-value", encoding="utf-8")
    recordings.checkpoint("input_start", "0001")
    (workspace / "orders.py").write_text("total = 1", encoding="utf-8")
    recordings.checkpoint("input_end", "0001")
    recordings.finish()

    # The recordings are not event logs: closing a chat counts its events without reading them.
    from agentbench.observe.store import summarize
    assert summarize(run) == {}
    files = chat.files({})
    assert files["manifest"]["workspace"] == str(workspace.resolve()) and "orders.py" in files["baseline"]["entries"]
    changed = [change for event in files["events"] for change in event["changes"]]
    assert [change["path"] for change in changed] == ["orders.py"]
    assert chat.files({"blob": [changed[0]["after"]["blob"]]})["text"] == "total = 1"
    extra = chat.files({"root": ["added"]})
    note = extra["baseline"]["entries"]["notes.txt"]
    assert note["redacted"] and chat.files({"root": ["added"], "blob": [note["blob"]]})["text"] == "key [REDACTED]"
    with pytest.raises(ValueError):
        chat.files({"root": ["../steps"]})
    status, body = request(port, "GET", "/api/chat/files?root=added")
    assert status == 200 and json.loads(body)["manifest"]["workspace"] == str(added.resolve())
    assert request(port, "GET", "/api/chat/files?root=nowhere")[0] == 404


def test_files_are_unavailable_before_the_agent_starts(tmp_path):
    chat = preparing(tmp_path)
    assert chat.files({}) == {"available": False, "events": [], "next": None, "warnings": []}
