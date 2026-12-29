"""A live reader must never hold a mutable producer file open during replacement."""
import pytest

from agentbench.trajectory.atif import TraceBuffer
from agentbench.capture.live import tail
from agentbench.trajectory.atif.reader import read_evidence
from agentbench.trajectory.metadata import capture_target
from tests.atif_fixtures import event, lines, save


def unexpected(exc, stage, name):
    pytest.fail(f"{stage} failed for {name}: {exc}")


def test_only_published_metadata_is_opened(tmp_path, monkeypatch):
    trace = TraceBuffer("run", "example", require_client=True)
    reader = tail.EvidenceTail(tmp_path)
    save(tmp_path / "run.json", {"turns": [{"turn": 1}, {"turn": 2}]})
    save(tmp_path / "request/target.json", {"runtime": {"atif": {"source": "langgraph"}}})
    reader.metadata(trace, unexpected)
    seen = set()
    original = tail.artifact_file

    def checked(root, name):
        seen.add(name)
        return original(root, name)

    monkeypatch.setattr(tail, "artifact_file", checked)
    reader.turn(1)
    trace.turn(1, "hello")
    folder = tmp_path / "steps/0001"
    lines(folder / "framework.jsonl", [event("execution_start", input_id="0001", invocation_id="current")])
    lines(folder / "acp-events.jsonl", [event("session", sessionId="main")])
    files = {
        "steps/0001/input.json": {"input_id": "0001", "payload": "stored"},
        "steps/0001/request.json": {"note": "sample-secret"},
        "steps/0001/result.json": {"status": "succeeded"},
        "steps/0001/acp-summary.json": {"session": {"sessionId": "main"}},
        "session/output/acp-summary.json": {"session": {"sessionId": "main"}},
        "otel/status.json": {"profile": "python-auto"},
    }
    for path, data in files.items():
        save(tmp_path / path, data)
    assert reader.poll(trace, unexpected)
    assert all(path.endswith(".jsonl") for path in seen)
    assert not trace.artifacts
    live = trace.evidence()
    assert live.inputs[0]["record"] == {"input_id": "0001", "payload": "hello"}
    assert live.inputs[0]["context"]["invocation_id"] == "current"
    assert live.delivery.sessions == {"main"}
    assert not trace.artifacts

    seen.clear()
    reader.turn_end(2)  # Not posted.
    reader.turn_end(1)
    assert reader.poll(trace, unexpected)
    turn_files = {f"steps/0001/{name}.json" for name in ("input", "request", "result")}
    assert {name for name in seen if name.endswith(".json")} == turn_files
    assert set(trace.artifacts) == turn_files
    assert trace.artifacts["steps/0001/request.json"]["note"] == "sample-secret"
    assert trace.evidence().inputs[0]["record"]["payload"] == "stored"
    seen.clear()
    assert not reader.poll(trace, unexpected)
    assert all(path.endswith(".jsonl") for path in seen)

    assert reader.poll(trace, unexpected, final=True)
    assert trace.run["turns"] == [{"turn": 1}]
    assert trace.profile == "python-auto"
    assert set(trace.artifacts) == set(files) - {"otel/status.json"}
    assert not reader.poll(trace, unexpected, final=True)


def test_cancelled_turn_is_reconciled_on_worker_shutdown(tmp_path):
    trace = TraceBuffer("run", "example")
    reader = tail.EvidenceTail(tmp_path)
    reader.turn(1)
    path = "steps/0001/request.json"
    save(tmp_path / path, {"input": "last request"})
    assert not reader.poll(trace, unexpected)
    assert reader.poll(trace, unexpected, final=True)
    assert trace.artifacts[path]["input"] == "last request"


@pytest.mark.parametrize("lifecycle, expected", [
    ([event("session", sessionId="main")], {"main"}),
    ([event("prompt_started", session_id="main")], {"main"}),
    ([event("session", sessionId="main"), event("prompt_started", session_id="child")], set()),
    ([], set()),
])
def test_child_updates_do_not_establish_root_sessions(lifecycle, expected):
    trace = TraceBuffer("run", "example")
    trace.turn(1, "hello")
    for row in lifecycle:
        trace.event(row)
    for session in ("main", "child"):
        trace.event(event("session_update", session_id=session, update={}))
    assert trace.evidence().delivery.sessions == expected
    assert read_evidence(trace, builder_version=31).delivery.sessions == {"main", "child"}


@pytest.mark.parametrize("session", ["main", "child"])
def test_matching_call_id_does_not_move_child_output_to_root(session):
    from tests.test_atif_live_projection import call, reply, snapshot

    trace = TraceBuffer("run", "example", require_client=True)
    trace.turn(1, "hello")
    trace.event(event("session", sessionId="main"))
    trace.event(event("llm_request", call_id="lookup", payload={}))
    trace.event(event("client_response", call_id="lookup", complete=True, client_payload=reply("", call())))
    trace.event(event("session_update", session_id=session, update={
        "sessionUpdate": "tool_call_update", "toolCallId": "tool",
        "status": "completed", "rawOutput": "response"}))
    doc, metadata = snapshot(trace)
    step = doc["steps"][-1]
    if session == "main":
        assert step["observation"]["results"][0]["content"] == "response"
    else:
        assert "observation" not in step
        assert metadata["unassigned_records"][0]["content"] == "response"


def test_frozen_target_selects_langfuse_before_worker_finishes(tmp_path):
    from tests.test_atif_native_acp import native

    (tmp_path / "agent.toml").write_text(
        'framework = "langgraph"\n[runtime]\ntype = "docker"\n[otel]\nprofile = "langfuse-auto"\n',
        encoding="utf-8")
    save(tmp_path / "request/target.json", capture_target(tmp_path))
    trace = TraceBuffer("run", "example")
    reader = tail.EvidenceTail(tmp_path)
    reader.metadata(trace, unexpected)
    trace.turn(1, "hello")
    reader.turn(1)
    lines(tmp_path / "otel/spans.jsonl", [
        native("langfuse-sdk", "agent", 1, {"langfuse.observation.type": "agent"})])
    reader.poll(trace, unexpected)
    assert trace.profile is None
    live = trace.evidence()
    assert live.source == "langfuse"
    assert len(live.spans) == 1
