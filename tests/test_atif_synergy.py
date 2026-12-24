"""A failed invocation can have a verified input and no SDK output."""
import pytest

from agentbench.trajectory.atif.reader import read_evidence
from tests.atif_fixtures import event, call, response
from tests.test_atif_native_acp import native, fixture, NS, exchange


@pytest.mark.parametrize("case", ["ok", "args", "name", "id", "early", "reuse", "role", "old"])
def test_later_tool_call_is_not_an_inference_span(tmp_path, case):
    calls = exchange("a", [], response("text", [call()]))
    if case == "reuse":
        calls += exchange("b", [], response("another", [call()]))
    part = {"type": "tool_call", "id": "wrong" if case == "id" else "tool-1",
            "name": "other" if case == "name" else "calculate_sum",
            "arguments": {"a": 0 if case == "args" else 19, "b": 23}}
    msg = {"role": "user" if case == "role" else "assistant", "parts": [part]}
    row = native("gen_ai", "chat m", 1, {"gen_ai.operation.name": "chat", "gen_ai.input.messages": [msg]})
    if case != "early":
        row["span"]["startTimeUnixNano"] = str(NS + 500)
    fixture(tmp_path, "synergy", [row], calls)
    data = read_evidence(tmp_path, builder_version=22 if case == "old" else 23)
    assert not any(m.get("agent_otel") for m in data.models)
    assert data.models[0]["output"]["text"] == "text"
    found = [m["reply_evidence"]["kind"] for m in data.models if m.get("reply_evidence")]
    assert found == (["tool_call_in_later_input"] if case == "ok" else [])


@pytest.mark.parametrize("case", ["ok", "other", "old", "model", "clock", "scope", "duplicate",
                                  "ambiguous", "args", "tool", "schema", "truncated", "no_error"])
def test_synergy_interrupted_model_request(tmp_path, case):
    messages = [{"role": "assistant", "content": None, "tool_calls": [call()]},
                {"role": "tool", "tool_call_id": "tool-1", "content": "42"}]
    fn = {"name": "calculate_sum", "description": "add", "parameters": {"type": "object"}}
    payload = {"model": "m", "messages": messages, "tools": [{"type": "function", "function": fn}]}
    observed = [{"role": "assistant", "parts": [{"type": "text", "content": ""},
                 {"type": "tool_call", "id": "tool-1", "name": fn["name"],
                  "arguments": {"a": 0 if case == "args" else 19, "b": 23}}]},
                {"role": "tool", "parts": [{"type": "tool_call_response", "id": "tool-1",
                                            "response": "41" if case == "tool" else "42"}]}]
    attrs = {"gen_ai.operation.name": "chat", "gen_ai.request.model": "x" if case == "model" else "m",
             "gen_ai.input.messages": observed,
             "gen_ai.tool.definitions": [{"type": "function", "name": fn["name"], "description": "add",
                                         "inputSchema": {} if case == "schema" else fn["parameters"]}]}
    spans = [native("other" if case == "scope" else "gen_ai", "chat m", 1, attrs)]
    if case == "duplicate":
        spans.append(native("gen_ai", "chat m", 2, attrs))
    if case == "clock":
        spans[0]["span"]["startTimeUnixNano"] = str(NS + 1)
    events = []
    for cid in ("a", "b") if case == "ambiguous" else ("a",):
        events.append(event("llm_request", call_id=cid, payload=payload, truncated=case == "truncated"))
        if case != "no_error":
            events.append(event("llm_error", call_id=cid, error_code="disconnected", error="Client disconnected."))
    fixture(tmp_path, "other" if case == "other" else "synergy", spans, events)
    bundle = read_evidence(tmp_path, builder_version=22 if case == "old" else 23)
    assert len(bundle.models) == (2 if case == "ambiguous" else 1)
    assert any(i.code == "agent_otel_models_missing" for i in bundle.issues)
    assert sum(bool(m.get("agent_otel")) for m in bundle.models) == int(case == "ok")
    if case == "ok":
        model, = bundle.models
        assert model["native_observation"] == "request_only"
        assert model["terminal_failure"]["status"] == "failed"
        assert model["source"] == "wire" and not model["output"]["text"]
