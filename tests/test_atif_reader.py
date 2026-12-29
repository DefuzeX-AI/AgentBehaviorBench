from tests.atif_fixtures import fixture, save, lines, event
from agentbench.trajectory.atif.reader import read_evidence
import pytest


@pytest.mark.parametrize("layout", ["standalone", "steps", "legacy"])
def test_layout_input_and_full_raw_records(tmp_path, layout):
    fixture(tmp_path, layout)
    bundle = read_evidence(tmp_path)
    assert bundle.inputs[0]["record"]["payload"] == "你好 ¡España!"
    assert len(bundle.models) == len(bundle.tools) == 1
    assert len(bundle.spans) == 3
    assert bundle.models[0]["source"] == "wire+framework"
    assert bundle.models[0]["input"]["model"] == "configured-model"
    assert bundle.models[0]["output"]["model"] == "observed-model"


def test_old_flat_trajectory_never_used(tmp_path):
    fixture(tmp_path)
    save(tmp_path / "trajectory.json", {"steps": [{"output": "wrong old output"}]})
    assert read_evidence(tmp_path).models[0]["output"]["text"] == "你好 ¡España!"


def test_unfinished_requires_explicit_opt_in(tmp_path):
    fixture(tmp_path, finished=False)
    with pytest.raises(ValueError, match="allow-incomplete"):
        read_evidence(tmp_path)
    assert any(i.code == "incomplete_run" for i in read_evidence(tmp_path, allow_incomplete=True).issues)


def test_missing_native_and_version_are_not_replaced_by_registry(tmp_path):
    fixture(tmp_path)
    (tmp_path / "request/target.json").unlink()
    assert read_evidence(tmp_path).target == {}


def test_retries_keep_two_wire_attempts_not_two_callback_answers(tmp_path):
    fixture(tmp_path, tool=False)
    lines(tmp_path / "network.jsonl", [event("llm_request", call_id=cid, framework_span_id="model", payload={})
        for cid in ("retry-1", "retry-2")])
    bundle = read_evidence(tmp_path)
    assert len(bundle.models) == 2
    assert all(m["output"].get("text") in (None, "") for m in bundle.models)
    assert all(m.get("shared_framework_output") for m in bundle.models)


def test_incomplete_raw_line_is_preserved_as_evidence(tmp_path):
    fixture(tmp_path)
    with (tmp_path / "network.jsonl").open("a", encoding="utf-8") as stream:
        stream.write('{"event":"llm_delta","data":')
    bundle = read_evidence(tmp_path)
    assert any(r["raw"].get("unparsed_line") == '{"event":"llm_delta","data":' for r in bundle.raw_records)
    assert any(i.code == "invalid_raw_record" for i in bundle.issues)


def test_delivery_uses_same_langfuse_ancestry_and_does_not_read_future_traffic(tmp_path):
    from tests.test_atif_native_acp import native, exchange
    from tests.atif_fixtures import response
    from agentbench.trajectory.atif import TraceBuffer, generate_trajectory

    run = {"run_id": "r", "agent_id": "sample", "status": "succeeded", "client_responses": {}}
    target = {"runtime": {"adapter": {"type": "langgraph"}}, "architecture": {"source_revision": "v"}}
    save(tmp_path / "run.json", run)
    save(tmp_path / "request/target.json", target)
    save(tmp_path / "otel/status.json", {"profile": "langfuse-auto"})
    save(tmp_path / "steps/0001/input.json", {"input_id": "t", "payload": "hello"})
    messages = [{"role": "user", "content": "hello"}]
    reply = response("answer")
    events = exchange("c", messages, reply)
    lines(tmp_path / "logs/network.jsonl", events)
    generation = native("langfuse-sdk", "invoke", 2, {
        "langfuse.observation.type": "generation", "langfuse.observation.input": messages,
        "langfuse.observation.output": {"role": "assistant", "content": "answer"}}, parent=1)
    parent = native("langfuse-sdk", "agent", 1, {"langfuse.observation.type": "agent"})
    lines(tmp_path / "otel/spans.jsonl", [generation, parent])
    trace = TraceBuffer("r", "sample", target=target, profile="langfuse-auto", require_client=True)
    trace.turn(1, "hello")
    for n, row in enumerate(events, 1):
        trace.event(row, line=n)
    trace.event(generation, file="otel/spans.jsonl", line=1)
    early = trace.evidence()
    assert len(early.spans) == 1
    unfinished = read_evidence(tmp_path)
    assert not early.models and not unfinished.models
    assert [e.record_ids for e in unfinished.issues if e.code == "unconfirmed_client_delivery"] == [["c"]]
    assert all(e.code != "unconfirmed_client_delivery" for e in early.issues)
    sidecar = {"complete": True, "call_id": "c", "client_payload": reply}
    name = "logs/client_responses/c.json"
    save(tmp_path / name, sidecar)
    trace.event(event("client_response", **sidecar), file=name)
    trace.event(parent, file="otel/spans.jsonl", line=2)
    live = trace.evidence()
    archive = read_evidence(tmp_path)
    assert live.source == archive.source == "langfuse"
    assert len(live.spans) == len(archive.spans) == 2
    assert live.spans == archive.spans and len(early.spans) == 1
    assert live.models[0]["span"] == archive.models[0]["span"]
    assert live.spans[live.models[0]["span"]]["parent"] in live.spans
    assert generate_trajectory(trace)["steps"] == generate_trajectory(tmp_path)["steps"]
    assert [s["source"] for s in generate_trajectory(early)["steps"]] == ["user"]


def test_responses_link_requires_same_call_in_request():
    from agentbench.trajectory.atif.model_context import _matches_request

    emitted = {"id": "a", "name": "read", "arguments": {"n": 1}}
    entry = {"tool_call_id": "a", "message_index": 1}
    call = {"type": "function_call", "call_id": "a", "name": "read", "arguments": '{"n":1}'}
    value = {"type": "function_call_output", "call_id": "a", "output": "ok"}
    assert _matches_request({"input": [call, value]}, entry, emitted)
    for bad in ([{**call, "arguments": '{"n":true}'}, value],
                [call, value, call], [value, call], [call, {**value, "call_id": "b"}]):
        assert not _matches_request({"input": bad}, entry, emitted)
