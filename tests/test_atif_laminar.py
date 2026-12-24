"""Laminar's LiteLLM model spans have OpenAI messages and no GenAI operation name."""
from copy import deepcopy

from agentbench.trajectory.evidence.otel import inference, operations
from tests.test_atif_acp_otel import exported_span


def test_laminar_tool_call_is_normalized_without_changing_its_archived_row():
    span = exported_span("litellm.completion", 1, **{
        "lmnr.span.type": "LLM",
        "gen_ai.input.messages": [{"role": "user", "content": "Check the file"}],
        "gen_ai.output.messages": [{"role": "assistant", "content": None, "tool_calls": [{
            "id": "call-2", "type": "function", "function": {"name": "read", "arguments": '{"path":"demo"}'}
        }]}],
    })
    span["scope"] = {"name": "lmnr.tracer"}
    before = deepcopy(span)
    ref = {"file": "otel/spans.jsonl", "line": 1, "raw": span}
    model, = operations([ref])
    assert model["kind"] == "model"
    assert inference(model)["output"]["tool_calls"] == [{"id": "call-2", "name": "read", "arguments": {"path": "demo"}}]
    assert span == before
    span["scope"]["name"] = "unrelated"
    other, = operations([ref])
    assert other["kind"] == "span"
