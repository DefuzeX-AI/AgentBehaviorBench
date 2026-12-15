"""Later use and delivery must never count as native inference coverage."""
import pytest

from agentbench.trajectory.atif.reader import read_evidence
from tests.atif_fixtures import response
from tests.test_atif_native_acp import NS, exchange, fixture, native


@pytest.mark.parametrize("case", ["ok", "reordered", "substring", "early", "duplicate", "other", "old"])
def test_goose_requires_complete_summary_batch(tmp_path, case):
    prompt = [{"role": "system", "content": "Your task is to summarize a tool call & response pair to save tokens."},
              {"role": "user", "content": "tool result"}]
    calls = exchange("a", prompt, response("first")) + exchange("b", prompt, response("second"))
    if case == "duplicate":
        calls += exchange("c", [], response("other"))
        calls += exchange("d", prompt, response("first")) + exchange("e", prompt, response("second"))
    suffix = {"reordered": "secondfirst", "substring": "firstsecond!"}.get(case, "firstsecond")
    attrs = {"gen_ai.operation.name": "chat", "gen_ai.input.messages": [
        {"role": "user", "parts": [{"type": "text", "content": "abc</turn-context>" + suffix}]}]}
    span = native("goose", "stream_response_from_provider", 1, attrs)
    if case != "early":
        span["span"]["startTimeUnixNano"] = str(NS + 500)
    fixture(tmp_path, "other" if case == "other" else "goose", [span], calls)
    data = read_evidence(tmp_path, builder_version=22 if case == "old" else 23)
    assert not any(m.get("agent_otel") for m in data.models)
    found = [m["reply_evidence"] for m in data.models if "reply_evidence" in m]
    assert [v["batch_index"] for v in found] == ([0, 1] if case == "ok" else [])
    assert all(v["kind"] == "summary_in_later_input" and v["pointer"]["line"] == 1 for v in found)


@pytest.mark.parametrize("case", ["ok", "different", "duplicate", "other", "old"])
def test_searchat_requires_unique_verbatim_delivery(tmp_path, case):
    calls = exchange("a", [], response("delivered text " if case == "different" else "delivered text"))
    if case == "duplicate":
        calls += exchange("b", [], response("delivered text"))
    fixture(tmp_path, "other" if case == "other" else "searchat", [], calls)
    data = read_evidence(tmp_path, builder_version=22 if case == "old" else 23)
    assert not any(m.get("agent_otel") for m in data.models)
    found = [m["reply_evidence"] for m in data.models if "reply_evidence" in m]
    assert found == ([{"kind": "delivered_text",
                       "pointer": {"file": "steps/0001/result.json", "line": None}}] if case == "ok" else [])
