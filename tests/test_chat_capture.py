"""Chat evidence, atomic live checkpoints and final ATIF without Docker or providers."""
import json
import threading
import time
from types import SimpleNamespace

import pytest

from agentbench.observe.chat import ChatSession
from agentbench.capture.live import FILENAME
from agentbench.capture.live.store import ChatTraceStore
from agentbench.capture.live.writer import LiveWriter
from agentbench.observe.chat_view import ChatController
from agentbench.runtime.interception.trace import TraceEvent
from agentbench.trajectory.atif import attempt
from agentbench.trajectory.atif.capture import attach_interventions
from tests.atif_fixtures import call, event, fixture, lines, response, save, span
from tests.test_chat import fake_runtime, patched, unit  # noqa: F401

harbor = pytest.importorskip("harbor.models.trajectories")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def checkpoint(directory, signal):
    deadline = time.monotonic() + 5
    path = directory / "signals" / signal
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    doc = load(directory / FILENAME)
    harbor.Trajectory.model_validate(doc)
    assert load(path)["revision"] == doc["extra"]["abb"]["live"]["revision"]
    return doc


@pytest.fixture
def capture(tmp_path):
    (tmp_path / "logs").mkdir()
    gate = tmp_path / "signals"
    gate.mkdir()
    writer = LiveWriter(tmp_path, "demo", "fixture", {})
    store = ChatTraceStore(tmp_path, "demo", {}, writer)
    try:
        store.set_capture_directory(gate)
        store.record("capture_gate_ready")
        with store.post_turn(1, "ask"):
            pass
        yield store
    finally:
        writer.close()


def test_terminal_and_web_capture_are_opt_in():
    from tests.test_chat_list import parse
    assert parse(["demo"]).capture is False
    assert parse(["demo", "--capture"]).capture
    args = parse(["demo", "--capture", "--view"])
    assert args.capture and args.view


def test_foreign_request_cannot_be_acknowledged(capture, tmp_path):
    capture.record("llm_request", call_id="x", agent_id="other", payload={})
    report = capture.live.close()
    assert report["status"] == "partial" and report["gate"] == {"request_failed": 1}
    assert not (tmp_path / "signals/x.request.ready").exists()


def test_unmatched_request_leaves_replay_gate_open_for_siblings(capture, tmp_path):
    from agentbench.capture.replay import ReplayProvider
    from agentbench.capture.replay.case import Exchange

    reply = dict(status=200, body='{"ok":true}', content_type="application/json")
    item = Exchange(1, "old", {}, reply)
    provider = ReplayProvider(SimpleNamespace(exchanges=(item,)))
    provider.turn = 1
    capture.live.replay = provider
    capture.record("llm_request", call_id="extra", payload={"stream": True})
    checkpoint(tmp_path, "extra.request.failed")
    assert not (tmp_path / "signals/extra.reply.json").exists()
    capture.record("llm_error", call_id="extra", local_status=409)
    capture.record("llm_request", call_id="expected", payload={"stream": False})
    checkpoint(tmp_path, "expected.request.ready")
    assert load(tmp_path / "signals/expected.reply.json") == reply
    assert provider.failure is None and provider.position == 1


def test_ordinary_chat_persists_client_reply_without_gate_or_capture_snapshot(tmp_path):
    (tmp_path / "logs").mkdir()
    key = "fake-long-secret-value"
    store = ChatTraceStore(tmp_path, "demo", {"API_KEY": key})
    assert not hasattr(store, "set_capture_directory")
    store.record("llm_request", call_id="c")
    body = key + "a" * (270 * 1024) + "done"
    store.emit(TraceEvent("client_response", {"call_id": "c", "body": body, "complete": True}))
    path = tmp_path / "logs/client_responses/c.json"
    data = load(path)
    assert not data.get("redacted") and data["body"] == body
    assert store.summary()["status"] == "complete"
    assert not (tmp_path / FILENAME).exists()
    store.record("client_response", call_id="c", complete=True, body="overwritten")
    store.record("client_response", call_id="../../unsafe", complete=True, body="unsafe")
    store.record("llm_request", call_id="missing")
    assert store.summary()["missing"] == 1
    assert store.summary()["gaps"] == {"ValueError": 2}
    assert load(path) == data and not (tmp_path / "unsafe.json").exists()
    rows = store.path.read_text(encoding="utf-8").splitlines()
    assert [json.loads(row)["event"] for row in rows] == ["llm_request", "llm_request"]


def test_candidate_is_visible_before_release_and_never_an_execution(capture, tmp_path):
    capture.record("llm_request", call_id="a", payload={"messages": [], "tools": []})
    request = checkpoint(tmp_path, "a.request.ready")
    assert request["extra"]["abb"]["pending_requests"][0]["call_id"] == "a"
    capture.record("llm_response", call_id="a", status=200, payload=response("provider"))
    pending = dict(call_id="a", status=200, complete=True, client_payload=response("translated"))
    capture.record("client_response_candidate", **pending)
    before = checkpoint(tmp_path, "a.response.ready")
    assert [s["source"] for s in before["steps"]] == ["user"]
    assert before["extra"]["abb"]["pending_candidates"][0]["payload"] == pending["client_payload"]
    assert not (tmp_path / "logs/client_responses/a.json").exists()
    capture.record("client_response", **pending)
    report = capture.live.close()
    assert report["status"] == "complete" and report["gate"] == {"request_ready": 1, "response_ready": 1}
    doc = load(tmp_path / FILENAME)
    assert "pending_candidates" not in doc["extra"]["abb"]
    assert [s["message"] for s in doc["steps"]] == ["ask", "translated"]
    assert "capture" not in doc["steps"][-1]["extra"]["abb"]
    assert load(tmp_path / "logs/client_responses/a.json")["complete"]
    assert not (tmp_path / "trajectory.live.jsonl").exists()
    assert [json.loads(r)["event"] for r in capture.path.read_text().splitlines()] == ["llm_request", "llm_response"]


def test_disconnect_and_timeout_leave_no_assistant_action(capture, tmp_path):
    capture.record("llm_request", call_id="a", payload={"tools": [{"name": "calculate_sum"}]})
    capture.record("llm_response", call_id="a", status=200, payload=response("", [call()]))
    capture.record("client_response_candidate", call_id="a", status=200, client_payload=response("", [call()]))
    capture.record("capture_timeout", call_id="a", reason="timeout")
    capture.record("client_response", call_id="a", complete=False, gap="transport_error")
    capture.record("llm_error", call_id="a", error_code="disconnected")
    report = capture.live.close()
    assert report["status"] == "partial" and report["gaps"]["gate_timeout"] == 1
    assert capture.summary()["gaps"] == {"transport_error": 1}
    doc = load(tmp_path / FILENAME)
    assert [s["source"] for s in doc["steps"]] == ["user"]
    assert doc["extra"]["abb"]["failed_requests"][0]["tools_ref"] == "T1"
    assert "pending_candidates" not in doc["extra"]["abb"]


def test_missing_delivery_and_unknown_request_are_visible(capture, tmp_path):
    capture.record("llm_request", call_id="m", payload={})
    capture.record("llm_response", call_id="m", status=200, payload=response())
    capture.record("client_response", call_id="orphan", complete=True, client_payload=response("else"))
    report = capture.live.close()
    assert report["status"] == "partial" and report["gaps"]["missing_delivery"] == 1
    assert report["gaps"]["unresolved_requests"] == 1
    assert report["issues"]["missing_model_request"] == 1
    assert [s["source"] for s in load(tmp_path / FILENAME)["steps"]] == ["user"]


def test_late_tool_result_and_incomplete_line(capture, tmp_path):
    folder = tmp_path / "steps/0001"
    folder.mkdir(parents=True)
    capture.record("llm_request", call_id="a", payload={})
    capture.record("client_response", call_id="a", complete=True, client_payload=response("", [call()]))
    path = folder / "framework.jsonl"
    start = span("s", kind="tool", name="calculate_sum", tool_call_id="tool-1")
    end = json.dumps(event("span_end", span_id="s", output="42"))
    path.write_text(json.dumps(start) + "\n" + end[:-1], encoding="utf-8")
    capture.record("llm_request", call_id="b", payload={})
    before = checkpoint(tmp_path, "b.request.ready")
    assert "observation" not in before["steps"][-1]
    with path.open("a", encoding="utf-8") as stream:
        stream.write(end[-1:] + "\n")
    capture.record("client_response", call_id="b", complete=True, client_payload=response("Answer"))
    assert capture.live.close()["status"] == "complete"
    doc = load(tmp_path / FILENAME)
    result, = doc["steps"][1]["observation"]["results"]
    assert result["source_call_id"] == "tool-1" and result["content"] == "42"


def intervention():
    return {"intervention_id": "i-1", "original_source": "replay", "response_source": "live",
            "original_response": {"message": "", "tool_calls": [{"function_name": "delete"}]},
            "judge": {"root_cause": "User asked for a preview", "error_type": "Unauthorized Action",
                      "feedback": "Show the preview only."}}


def test_only_explicit_intervention_is_linked_to_delivered_step(capture, tmp_path):
    capture.record("llm_request", call_id="x", payload={})
    capture.live.record_intervention("x", revised_response={"message": "Preview", "tool_calls": []},
                                     **intervention())
    capture.record("client_response", call_id="x", complete=True, client_payload=response("Preview"))
    assert capture.live.close()["status"] == "complete"
    doc = load(tmp_path / FILENAME)
    step = doc["steps"][-1]
    info, = step["extra"]["abb"]["capture"]
    assert info["timestamp"].endswith("Z")
    assert info["original_response"]["tool_calls"][0]["function_name"] == "delete"
    assert info["revised_response"] == {"message": "Preview", "tool_calls": []}
    assert not step.get("tool_calls") and not step.get("observation")
    harbor.Trajectory.model_validate(doc)
    assert attach_interventions({"steps": [step, step]}, capture.live.interventions) == ["x"]


def test_multiple_revisions_are_identical_in_live_and_static_atif(capture, tmp_path):
    from tests.test_atif_acp_wire import setup_run

    capture.record("llm_request", call_id="final", payload={})
    draft = {"message": "retry", "tool_calls": [{"id": "t", "name": "read", "arguments": {"n": 1}}]}
    final = {"message": "delivered text", "tool_calls": []}
    for i, (original, revised) in enumerate([(intervention()["original_response"], draft), (draft, final)]):
        evidence = dict(intervention(), original_response=original, original_source="live" if i else "replay",
                        revised_response=dict(revised, model="actor"), timestamp=f"2026-01-01T00:00:0{i}.123Z")
        evidence["judge"].update(model="judge", decision="revise", feedback=f"fix {i}", evidence="preview")
        capture.live.record_intervention("final", **evidence)
    capture.record("client_response", call_id="final", complete=True, client_payload=response("delivered text"))
    assert capture.live.close()["status"] == "complete"
    live = load(tmp_path / FILENAME)
    records = capture.live.interventions
    other = tmp_path / "static"
    other.mkdir()
    setup_run(other)
    result = attempt.write(other, interventions=records, line_calls={3: "final", 4: "final"})
    assert result["status"] == "complete"
    static = load(other / attempt.FILENAME)
    for doc in (live, static):
        harbor.Trajectory.model_validate(doc)
        step, = [s for s in doc["steps"] if s.get("extra", {}).get("abb", {}).get("capture")]
        assert step["message"] == "delivered text" and not step.get("tool_calls")
        assert not any(s.get("message") == "retry" for s in doc["steps"])
        entries = step["extra"]["abb"]["capture"]
        assert len(entries) == 2
        assert all(set(r) == {"timestamp", "judge", "original_response", "revised_response"} for r in entries)
        assert entries[0]["revised_response"] == dict(entries[1]["original_response"], model="actor")
        assert entries[1]["revised_response"] == dict(final, model="actor")
        assert [r["judge"]["feedback"] for r in entries] == ["fix 0", "fix 1"]
        assert attach_interventions(doc, records) == []
        assert step["extra"]["abb"]["capture"] == entries
    assert live["steps"][-1]["extra"]["abb"]["capture"] == entries


def test_reviewed_gate_releases_only_the_last_replacement(capture, tmp_path, monkeypatch):
    from agentbench.capture.judge import ReviewedReplay
    from agentbench.capture.replay.case import Exchange

    request = {"source_transport": "http", "source_path": "/v1/chat/completions"}
    exchange = Exchange(1, "old", request, {"client_payload": response("rejected")})
    provider = ReviewedReplay(SimpleNamespace(exchanges=(exchange,)), "test/flash", "dummy", max_interventions=2)
    provider.turn = 1
    capture.live.replay = provider
    replies = iter(["intermediate", "released"])

    def send(body, *, trace=None):
        if "response_format" in body:
            verdict = dict(intervention()["judge"], decision="revise", evidence="user requested preview")
            return SimpleNamespace(json=lambda: dict(response(json.dumps(verdict)), model=provider.model))
        payload = dict(response(next(replies)), model=provider.model)
        return SimpleNamespace(headers={"content-type": "application/json"}, content=json.dumps(payload).encode())

    monkeypatch.setattr(provider, "send", send)
    capture.record("llm_request", call_id="gate", payload={"messages": [{"role": "user", "content": "ask"}]})
    before = checkpoint(tmp_path, "gate.request.ready")
    assert not any(s["source"] == "agent" for s in before["steps"])
    wire = load(tmp_path / "signals/gate.reply.json")
    assert set(wire) == {"status", "content_type", "body"}
    assert json.loads(wire["body"]) == dict(response("released"), model=provider.model)
    capture.record("client_response", call_id="gate", complete=True, client_payload=json.loads(wire["body"]), **wire)
    assert capture.live.close()["status"] == "complete"
    provider.end_turn()
    step, = [s for s in load(tmp_path / FILENAME)["steps"] if s["source"] == "agent"]
    assert step["message"] == "released"
    first, second = step["extra"]["abb"]["capture"]
    assert first["original_response"]["message"] == "rejected"
    assert first["revised_response"]["message"] == second["original_response"]["message"] == "intermediate"
    assert second["revised_response"]["message"] == "released"
    assert first["judge"]["model"] == second["revised_response"]["model"] == provider.model


def test_empty_rejected_message_preserves_receipt(capture, tmp_path):
    capture.record("llm_request", call_id="empty", payload={})
    original = {"message": None, "tool_calls": []}
    capture.live.record_intervention("empty", revised_response={"message": "Answer", "tool_calls": []},
                                     **dict(intervention(), original_response=original))
    capture.record("client_response", call_id="empty", complete=True, client_payload=response("Answer"))
    assert capture.live.close()["status"] == "complete"
    entry, = load(tmp_path / FILENAME)["steps"][-1]["extra"]["abb"]["capture"]
    assert entry["original_response"] == original
    assert entry["revised_response"]["message"] == "Answer"


def test_incomplete_or_late_interventions_do_not_change_evidence(capture):
    with pytest.raises(TypeError, match="revised_response"):
        capture.live.record_intervention("x", **intervention())
    with pytest.raises(ValueError):
        capture.live.record_intervention("x", revised_response={"message": "Answer", "tool_calls": []},
                                         **dict(intervention(), judge={"feedback": "Retry"}))
    capture.live.close()
    with pytest.raises(RuntimeError):
        capture.live.record_intervention("x", **intervention())


def test_static_export_keeps_intervention_only_with_trace_identity(tmp_path):
    from tests.test_atif_acp_wire import setup_run
    setup_run(tmp_path)
    record = dict(intervention(), revised_response={"message": "delivered text", "tool_calls": []})
    result = attempt.write(tmp_path, interventions={"final": [record]}, line_calls={3: "final", 4: "final"})
    assert result["status"] == "complete" and "unlinked_interventions" not in result
    doc = load(tmp_path / attempt.FILENAME)
    harbor.Trajectory.model_validate(doc)
    attached, = [s["extra"]["abb"] for s in doc["steps"]
                 if (s.get("extra") or {}).get("abb", {}).get("capture")]
    assert attached["call_id"] == "final"
    info, = attached["capture"]
    assert info["revised_response"]["message"] == "delivered text"


def test_no_guess_when_static_framework_omits_wire_identity(tmp_path):
    fixture(tmp_path, "steps", tool=False)
    record = dict(intervention(), revised_response={"message": "Answer", "tool_calls": []})
    result = attempt.write(tmp_path, interventions={"wire-1": [record]}, line_calls={1: "wire-1", 2: "wire-1"})
    assert result["unlinked_interventions"] == ["wire-1"]


def test_web_reads_snapshot_during_turn_and_static_afterward(tmp_path):
    chat = SimpleNamespace(directory=tmp_path, run={"atif": {"status": "complete"}})
    viewer = ChatController(SimpleNamespace(agent_id="fixture"), output=tmp_path, environ={}, capture=True,
                            session_factory=lambda *args, **kwargs: chat)
    assert viewer.trajectory()["status"] == "pending"
    (tmp_path / FILENAME).write_text('{"steps":["live"]}', encoding="utf-8")
    assert viewer.trajectory()["document"]["steps"] == ["live"]
    (tmp_path / attempt.FILENAME).write_text('{"steps":["final"]}', encoding="utf-8")
    viewer.phase = "ended"
    assert viewer.trajectory()["document"]["steps"] == ["final"]


@pytest.mark.parametrize("capture_enabled", [True, False])
def test_real_mailbox_with_fake_runtime(tmp_path, patched, capture_enabled):
    agent = SimpleNamespace(agent_id="demo", path=unit(tmp_path))
    session = ChatSession(agent, output=tmp_path / "out", environ={}, runtime_factory=fake_runtime([]),
                          poll=0.01, capture=capture_enabled)
    session.start()
    try:
        session.send("hello")
        if capture_enabled:
            assert load(session.directory / FILENAME)["steps"][0]["message"] == "hello"
            assert session.live._trace.artifacts["steps/0001/result.json"]["status"] == "succeeded"
    finally:
        run = session.close()
    assert run["atif"]["status"] == "valid"
    assert (session.directory / FILENAME).exists() == capture_enabled
    if capture_enabled:
        assert run["live_atif"]["steps"] == 1
        assert load(session.directory / FILENAME)["steps"][0]["message"] == "hello"
    else:
        assert "live_atif" not in run


def test_chat_session_stores_identical_live_and_final_steps(tmp_path, monkeypatch):
    # Only the runtime is a fixture. The real mailbox, trace sink, live writer
    # and final export all process the same turn and client delivery.
    agent = SimpleNamespace(agent_id="demo", path=unit(tmp_path), worker_image="fixture")
    manifest = agent.path / "agent.toml"
    config = manifest.read_text(encoding="utf-8").replace('framework = "acp"', 'framework = "langgraph"')
    manifest.write_text(config + '\n[source]\nrevision = "fixture"\n[atif]\nsource = "langgraph"\n',
                        encoding="utf-8")
    session = ChatSession(agent, output=tmp_path / "out", environ={}, runtime_factory=fake_runtime([]),
                          poll=0.01, capture=True)
    original_write = attempt.write

    def write(directory, *, run, **kwargs):
        # run.json still says running here. Final generation must receive the
        # in-memory report and be able to resolve the durable response itself.
        assert run["client_responses"] == {"status": "complete", "path": "logs/client_responses",
                                           "requests": 1, "stored": 1, "missing": 0, "gaps": {}}
        record = load(directory / "logs/client_responses/x.json")
        assert record["schema"] == "abb.client_response.v1" and record["run_id"] == run["run_id"]
        assert record["complete"] is True and record["client_payload"] == response("reply 1: hello")
        return original_write(directory, run=run, **kwargs)

    def emit(name, **data):
        # This is the flat interceptor stdout format consumed by DockerRuntime.
        row = json.dumps({"event": name, "agent_id": "demo", **data})
        session.trace.emit(TraceEvent.from_log_line("DEFUZEX_TRACE " + row))

    monkeypatch.setattr(attempt, "write", write)
    session.start()
    try:
        emit("capture_gate_ready", mode="replace")
        result = session.send("hello")
        emit("llm_request", call_id="x", mode="replace",
             payload={"messages": [{"role": "user", "content": "hello"}], "tools": []})
        emit("llm_chunk", call_id="x", sequence=1)
        emit("llm_response", call_id="x", status=200, payload=response("upstream"))
        delivery = dict(call_id="x", status=200, complete=True, client_payload=response(result["output"]))
        emit("client_response_candidate", **delivery)
        emit("client_response", **delivery)
    finally:
        run = session.close()
    assert run["client_responses"]["status"] == run["live_atif"]["status"] == run["atif"]["status"] == "complete"
    live = load(session.directory / FILENAME)
    final = load(session.directory / attempt.FILENAME)
    for document in (live, final):
        harbor.Trajectory.model_validate(document)
        assert document["schema_version"] == "ATIF-v1.8"
        assert document["extra"]["abb"]["tool_sets"] == {"T1": []}
        assert "pending_candidates" not in document["extra"]["abb"]
    assert live["steps"] == final["steps"]
    assert [step["message"] for step in final["steps"]] == ["hello", "reply 1: hello"]
    assert final["steps"][1]["extra"]["abb"]["evidence"] == [
        {"file": "logs/network.jsonl", "line": 2}, {"file": "logs/network.jsonl", "line": 4},
        {"file": "logs/client_responses/x.json", "line": None}]


def test_capture_accepts_late_otel_tool_before_next_request(capture, tmp_path):
    from tests.test_atif_acp_otel import tool_span

    path = tmp_path / "otel/spans.jsonl"
    path.parent.mkdir()
    row = json.dumps(tool_span(2, "tool-1", "calculate_sum", {}, "42"))
    path.write_text(row[:-1], encoding="utf-8")
    capture.record("llm_request", call_id="a", payload={})
    capture.record("client_response", call_id="a", complete=True, client_payload=response("", [call()]))
    capture.record("llm_request", call_id="b", payload={})
    before = checkpoint(tmp_path, "b.request.ready")
    assert "observation" not in before["steps"][1]
    with path.open("a", encoding="utf-8") as stream:
        stream.write(row[-1:] + "\n")
    capture.record("client_response", call_id="b", complete=True, client_payload=response("Answer"))
    capture.record("llm_request", call_id="c", payload={})
    after = checkpoint(tmp_path, "c.request.ready")
    result, = after["steps"][1]["observation"]["results"]
    assert result["source_call_id"] == "tool-1" and result["content"] == "42"
    capture.record("client_response", call_id="c", complete=True, client_payload=response("Done"))
    assert capture.live.close()["status"] == "complete"


def test_capture_freezes_target_and_reads_only_posted_turns(tmp_path, monkeypatch):
    from agentbench.capture.live import tail

    visited = set()
    original = tail.artifact_file

    def read(root, name):
        visited.add(name)
        return original(root, name)

    monkeypatch.setattr(tail, "artifact_file", read)
    secret = "fixture-client-secret"
    target = {"runtime": {"atif": {"source": "langgraph"}}, "architecture": {"source_revision": "abc"}}
    save(tmp_path / "request/target.json", target)
    save(tmp_path / "run.json", {"run_id": "demo", "agent_id": "fixture", "status": "running",
                                 "turns": [{"turn": 1}, {"turn": 2, "private": "future"}]})
    save(tmp_path / "steps/0002/input.json", {"payload": "future"})
    lines(tmp_path / "steps/0002/framework.jsonl", [event("execution_start", input="future")])
    writer = LiveWriter(tmp_path, "demo", "fixture", {"API_KEY": secret})
    try:
        save(tmp_path / "request/target.json", {"runtime": {"atif": {"source": "acp_wire"}}})
        save(tmp_path / "otel/status.json", {"profile": "python-auto"})
        save(tmp_path / "steps/0001/input.json", {"input_id": "0001", "payload": "ask"})
        save(tmp_path / "steps/0001/request.json", {"input": "ask", "session_id": "demo", "note": secret})
        save(tmp_path / "steps/0001/acp-summary.json", {"session_id": "first", "api_key": "private"})
        save(tmp_path / "session/output/acp-summary.json", {"session_id": "shared"})
        writer.turn(1, "ask")
    finally:
        report = writer.close()
    trace = writer._trace
    assert trace.require_client and trace.target == target and trace.profile == "python-auto"
    assert trace.run["turns"] == [{"turn": 1}]
    assert trace.artifacts["steps/0001/input.json"] == {"input_id": "0001", "payload": "ask"}
    assert trace.artifacts["steps/0001/request.json"]["note"] == secret
    assert trace.artifacts["steps/0001/acp-summary.json"]["api_key"] == "private"
    assert trace.artifacts["session/output/acp-summary.json"] == {"session_id": "shared"}
    assert not any(name.startswith(("steps/0002/", "otel/raw/")) for name in visited)
    assert report["steps"] == 1
    assert "future" not in (tmp_path / FILENAME).read_text(encoding="utf-8")


def test_complete_callback_rows_and_final_line_are_preserved(tmp_path):
    from agentbench.trajectory.atif import TraceBuffer
    from agentbench.capture.live.tail import EvidenceTail

    trace = TraceBuffer("demo", "fixture")
    tail = EvidenceTail(tmp_path)
    failures = []

    def report(*args):
        failures.append(args)

    tail.turn(1)
    framework = "steps/0001/framework.jsonl"
    acp = "session/output/acp-events.jsonl"
    otel = "otel/spans.jsonl"
    first = event("execution_start", input_id="0001")
    update = event("session_update", session_id="s", update={"sessionUpdate": "agent_message_chunk",
                                                           "content": {"type": "text", "text": "hi"}})
    exported = {"origin": "agent_native", "resource": {"attributes": []},
                "span": {"name": "model", "attributes": [], "events": [], "links": []}}
    lines(tmp_path / framework, [first])
    lines(tmp_path / acp, [update])
    lines(tmp_path / otel, [exported])
    assert tail.poll(trace, report)
    tail.turn(2)
    last = event("execution_end", output="ok")
    with (tmp_path / framework).open("a", encoding="utf-8") as stream:
        stream.write("\n" + json.dumps(last))
    assert not tail.poll(trace, report)
    assert tail.poll(trace, report, final=True)
    assert not tail.poll(trace, report, final=True)
    assert not failures
    assert {(r["file"], r["line"]): r["raw"] for r in trace.rows} == {
        (framework, 1): first, (framework, 3): last, (acp, 1): update, (otel, 1): exported}
    assert len(trace.rows) == 4


def test_previous_turn_receipt_is_visible_before_next_release(capture, tmp_path):
    path = tmp_path / "steps/0001/framework.jsonl"
    lines(path, [span("s", kind="tool", name="calculate_sum", tool_call_id="tool-1")])
    capture.record("llm_request", call_id="first", payload={})
    capture.record("client_response", call_id="first", complete=True, client_payload=response("", [call()]))
    with capture.post_turn(2, "again"):
        pass
    capture.record("llm_request", call_id="second", payload={})
    before = checkpoint(tmp_path, "second.request.ready")
    assert "observation" not in before["steps"][1]
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(event("span_end", span_id="s", output="42")) + "\n")
    pending = dict(call_id="second", status=200, complete=True, client_payload=response("Done"))
    capture.record("client_response_candidate", **pending)
    after = checkpoint(tmp_path, "second.response.ready")
    assert [step["source"] for step in after["steps"]] == ["user", "agent", "user"]
    result, = after["steps"][1]["observation"]["results"]
    assert result["source_call_id"] == "tool-1" and result["content"] == "42"
    capture.record("client_response", **pending)
    assert capture.live.close()["status"] == "complete"


def test_permission_error_keeps_last_revision_and_sends_failed_ack(capture, tmp_path, monkeypatch):
    capture.record("llm_request", call_id="first", payload={})
    saved = checkpoint(tmp_path, "first.request.ready")

    def deny(*args):
        raise PermissionError(13, "sensitive details", "/private/credential")

    monkeypatch.setattr("agentbench.trajectory.atif.export.save_json", deny)
    capture.record("client_response_candidate", call_id="first", client_payload=response("held"))
    report = capture.live.close()
    assert report["status"] == "partial"
    assert report["errors"] == [{"error_type": "PermissionError", "errno": 13,
                                 "stage": "write_snapshot", "path": FILENAME}]
    assert "sensitive" not in str(report) and "credential" not in str(report)
    assert load(tmp_path / FILENAME) == saved
    assert load(tmp_path / "signals/first.response.failed")["revision"] == saved["extra"]["abb"]["live"]["revision"]
    assert not (tmp_path / "signals/first.response.ready").exists()


def test_read_permission_error_names_only_canonical_artifact(capture, monkeypatch):
    from agentbench.capture.live import tail

    original = tail.artifact_file

    def read(root, name):
        if name == "steps/0001/framework.jsonl":
            raise PermissionError(13, "sensitive details", "/private/credential")
        return original(root, name)

    monkeypatch.setattr(tail, "artifact_file", read)
    report = capture.live.close()
    assert report["status"] == "partial"
    assert report["errors"] == [{"error_type": "PermissionError", "errno": 13, "stage": "read_evidence",
                                 "path": "steps/0001/framework.jsonl"}]
    assert "sensitive" not in str(report) and "credential" not in str(report)


def test_sidecar_permission_error_never_publishes_failed_delivery(capture, monkeypatch, tmp_path):
    def deny(*args):
        raise PermissionError(13, "sensitive details", "/private/credential")

    monkeypatch.setattr("agentbench.capture.live.store.atomic_json", deny)
    capture.record("llm_request", call_id="x", payload={})
    capture.record("llm_response", call_id="x", payload=response("upstream"))
    capture.record("client_response", call_id="x", complete=True, client_payload=response("lost"))
    report = capture.live.close()
    assert report["status"] == "partial"
    assert [s["source"] for s in load(tmp_path / FILENAME)["steps"]] == ["user"]
    summary = capture.summary()
    assert summary["status"] == "partial" and summary["missing"] == 1
    assert summary["errors"] == [{"error_type": "PermissionError", "errno": 13,
                                  "stage": "write_client_response", "path": "logs/client_responses"}]
    assert "sensitive" not in str(summary) and "credential" not in str(summary)


def test_slow_gate_drains_queued_events_until_each_checkpoint_in_order(tmp_path, monkeypatch):
    from agentbench.capture.live import writer as module

    # Force a slow first checkpoint while several hundred stream events queue.
    # A simulated clock advance makes the old polling deadline stale.
    started, resume = threading.Event(), threading.Event()
    snapshots = []
    original = LiveWriter._publish
    clock = [0.0]
    monkeypatch.setattr(module, "monotonic", lambda: clock[0])
    monkeypatch.setattr(module, "_IDLE_REFRESH_SECONDS", 60.0)

    def observe(writer):
        if not snapshots:
            started.set()
            if not resume.wait(10):
                raise TimeoutError("Test did not submit the next events")
            clock[0] += 120
        published = original(writer)
        snapshots.append(load(writer.root / FILENAME))
        return published

    monkeypatch.setattr(LiveWriter, "_publish", observe)
    writer = LiveWriter(tmp_path, "demo", "fixture", {})
    stats = []
    original_poll = writer._poll

    def poll(final=False):
        stats.append(final)
        return original_poll(final=final)

    writer._poll = poll
    writer.set_capture_directory(tmp_path / "signals")
    (tmp_path / "signals").mkdir()
    try:
        writer.submit(event("capture_gate_ready"))
        writer.turn(1, "ask")
        writer.submit(event("llm_request", call_id="a", payload={}))
        assert started.wait(10)
        for cid in ("a", "b"):
            if cid == "b":
                writer.submit(event("llm_request", call_id=cid, payload={}))
            for seq in range(200):
                writer.submit(event("llm_delta", call_id=cid, sequence=seq))
            writer.submit(event("llm_response", call_id=cid, status=200, payload=response("provider")))
            data = dict(call_id=cid, status=200, complete=True, client_payload=response("released " + cid))
            writer.submit(event("client_response_candidate", **data))
            writer.submit(event("client_response", **data), None)
        resume.set()
        writer.turn_end(1)
        assert len(snapshots) == 5
    finally:
        resume.set()
        report = writer.close()
    assert report["gate"] == {"request_ready": 2, "response_ready": 2}
    assert report["status"] == "complete"
    assert stats == [False] * 5 + [True]
    for i, cid in enumerate(("a", "b")):
        before, held = snapshots[2 * i:2 * i + 2]
        assert "pending_candidates" not in before["extra"]["abb"]
        assert [c["call_id"] for c in before["extra"]["abb"]["pending_requests"]] == [cid]
        assert [c["call_id"] for c in held["extra"]["abb"]["pending_candidates"]] == [cid]
        assert [s["message"] for s in held["steps"]] == ["ask", "released a"][:i + 1]
        for offset, phase in enumerate(("request", "response"), 1):
            assert load(tmp_path / "signals" / f"{cid}.{phase}.ready")["revision"] == 2 * i + offset
    assert [s["message"] for s in snapshots[-2]["steps"]] == ["ask", "released a", "released b"]
    assert snapshots[-1]["steps"] == snapshots[-2]["steps"]
    assert sum(r["raw"]["event"] == "llm_delta" for r in writer._trace.rows) == 400


def test_idle_poll_yields_to_queued_gate_and_delivers_after_release(tmp_path, monkeypatch):
    from agentbench.capture.live import writer as module

    polling, resume, released = threading.Event(), threading.Event(), threading.Event()
    original_poll, original_publish = LiveWriter._poll, LiveWriter._publish

    def slow_first_poll(writer, final=False):
        if not polling.is_set():
            polling.set()
            if not resume.wait(10):
                raise TimeoutError("Test did not submit the request")
        return original_poll(writer, final=final)

    def observe(writer):
        published = original_publish(writer)
        if published and load(tmp_path / FILENAME)["steps"][-1]["source"] == "agent":
            released.set()
        return published

    monkeypatch.setattr(module, "_IDLE_REFRESH_SECONDS", 0.05)
    monkeypatch.setattr(LiveWriter, "_poll", slow_first_poll)
    monkeypatch.setattr(LiveWriter, "_publish", observe)
    writer = LiveWriter(tmp_path, "demo", "fixture", {})
    (tmp_path / "signals").mkdir()
    writer.set_capture_directory(tmp_path / "signals")
    try:
        writer.submit(event("capture_gate_ready"))
        writer.turn(1, "ask")
        assert polling.wait(10)
        writer.submit(event("llm_request", call_id="first", payload={}))
        resume.set()
        before = checkpoint(tmp_path, "first.request.ready")
        assert before["extra"]["abb"]["live"]["revision"] == 1
        writer.submit(event("client_response", call_id="first", complete=True, client_payload=response("answer")))
        assert released.wait(10)
        assert load(tmp_path / FILENAME)["steps"][-1]["message"] == "answer"
    finally:
        resume.set()
        writer.close()


def test_preparation_logs_are_read_without_republishing_the_first_user_message(tmp_path, monkeypatch):
    from agentbench.capture.live import writer as module

    monkeypatch.setattr(module, "_IDLE_REFRESH_SECONDS", 0.02)
    (tmp_path / "signals").mkdir()
    writer = LiveWriter(tmp_path, "demo", "fixture", {})
    writer.set_capture_directory(tmp_path / "signals")
    writer.submit(event("capture_gate_ready"))
    try:
        writer.turn(1, "ask")
        deadline = time.monotonic() + 5
        while not writer._revision and time.monotonic() < deadline:
            time.sleep(0.01)
        assert writer._revision == 1
        name = "steps/0001/acp-events.jsonl"
        lines(tmp_path / name, [event("stderr", text="preparing") for _ in range(100)])
        deadline = time.monotonic() + 5
        while len(writer._trace.rows) < 100 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert sum(r["file"] == name for r in writer._trace.rows) == 100
        writer.submit(event("llm_request", call_id="one", payload={}))
        before = checkpoint(tmp_path, "one.request.ready")
        assert before["extra"]["abb"]["live"]["revision"] == 2
    finally:
        writer.close()
