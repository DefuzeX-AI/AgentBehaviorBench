"""Offline model evidence: provider IDs, native envelopes and LangChain blocks."""
from copy import deepcopy

import pytest

from agentbench.trajectory.atif.reader import read_evidence
from agentbench.trajectory.integrations.yuxi import split_content
from tests.atif_fixtures import call, response
from tests.test_atif_native_acp import exchange, fixture, native


@pytest.mark.parametrize("case", ["ok", "old", "other", "duplicate", "reused", "id", "text", "scope", "model"])
def test_bub_evicted_classifier_needs_a_unique_response_and_payload(tmp_path, case):
    attrs = {"gen_ai.request.model": "m", "gen_ai.response.id": "provider-1",
             "gen_ai.output.messages": [{"role": "assistant", "parts": [{"type": "text", "content": "yes"}]}]}
    spans = [native("other" if case == "scope" else "bub", "chat m", 1, attrs)]
    if case == "duplicate":
        spans.append(native("bub", "chat m", 2, attrs))
    reply = dict(response("no" if case == "text" else "yes"), id="different" if case == "id" else "provider-1")
    events = exchange("a", [{"role": "user", "content": "hello"}], reply)
    if case == "reused":
        events.extend(exchange("b", [], reply))
    if case == "model":
        events[0]["data"]["payload"]["model"] = "other"
    fixture(tmp_path, "other" if case == "other" else "bub", spans, events)
    records = read_evidence(tmp_path, builder_version=20 if case == "old" else 21).models
    assert len(records) == (2 if case == "reused" else 1)
    assert sum(bool(m.get("agent_otel")) for m in records) == int(case == "ok")
    if case == "ok":
        assert records[0]["input"]["messages"] == events[0]["data"]["payload"]["messages"]
        assert records[0]["native_observation"] == "reply_text"


@pytest.mark.parametrize("case", ["ok", "old", "other", "different_args", "ambiguous", "usage_only"])
def test_whip_model_keeps_full_exchange_only_for_matching_content(tmp_path, case):
    attrs = {"whip.span.kind": "llm", "gen_ai.operation.name": "chat", "gen_ai.request.model": "m",
             "gen_ai.usage.output_tokens": 3}
    if case != "usage_only":
        attrs["gen_ai.output.messages"] = [{"role": "assistant", "tool_calls": [call()]}]
    row = native("whip", "abb/m", 1, attrs)
    reply = response(None, [call(args='{"a":0}') if case == "different_args" else call()])
    reply["choices"][0]["message"]["reasoning"] = "wire only"
    events = exchange("a", [{"role": "user", "content": "hello"}], reply)
    if case == "ambiguous":
        events.extend(exchange("b", [], reply))
    fixture(tmp_path, "other" if case == "other" else "whip", [row], events)
    records = read_evidence(tmp_path, builder_version=20 if case == "old" else 21).models
    joined = [m for m in records if m.get("agent_otel") and m.get("call_id")]
    assert len(joined) == int(case == "ok")
    if case == "ok":
        assert len(records) == 1
        assert joined[0]["output"]["tool_calls"][0]["arguments"] == {"a": 19, "b": 23}
        assert joined[0]["output"]["reasoning"] == "wire only"
        assert joined[0]["source"] == "wire"
    if case == "usage_only":
        assert len(records) == 1 and not records[0].get("agent_otel")


@pytest.mark.parametrize("agent,version", [("yuxi", 20), ("other", 21), ("yuxi", 21)])
def test_yuxi_splits_only_known_generation_blocks(tmp_path, agent, version):
    blocks = [{"type": "text", "text": "a"}, {"type": "reasoning", "reasoning": "trace"},
              {"type": "text", "text": " b"}]
    row = native("langfuse-sdk", "ChatCompletionsAdapter", 1, {
        "langfuse.observation.type": "generation",
        "langfuse.observation.input": [{"role": "user", "content": "hello"}],
        "langfuse.observation.output": {"role": "assistant", "content": blocks}})
    fixture(tmp_path, agent, [row], exchange("a", [], response("a b")), "langfuse")
    model, = read_evidence(tmp_path, builder_version=version).models
    output = model["output"]
    if agent == "yuxi" and version >= 21:
        assert (output["text"], output["reasoning"]) == ("a b", "trace")
    else:
        assert output["text"] == blocks


@pytest.mark.parametrize("block", [{"type": "image"}, {"type": "text", "text": 2},
                                    {"type": "reasoning", "reasoning": "conflict"}])
def test_unknown_and_conflicting_blocks_stay_intact(block):
    output = {"text": [{"type": "text", "text": "ok"}, block], "reasoning": "existing"}
    original = deepcopy(output)
    assert split_content(output) == original == output
