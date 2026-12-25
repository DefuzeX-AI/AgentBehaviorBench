"""Regression checks for ATIF 1.8 model-visible context and prompt ordering."""
import json
from types import SimpleNamespace

import pytest
from harbor.models.trajectories import Trajectory

from agentbench.trajectory.atif.export import build_export
from agentbench.trajectory.atif.model_context import delta
from agentbench.trajectory.atif.slim import stored_document
from agentbench.trajectory.atif.wire_supplement import wire_supplement
from tests.atif_fixtures import lines, response
from tests.test_atif_acp_wire import setup_run
from tests.test_atif_call_evidence import without_receipt
from tests.test_atif_timeline import moment


@pytest.mark.parametrize("text", ["hello", "unrelated content", "before hello after", ""])
@pytest.mark.parametrize("when", [.98, 1.0, 1.04])
def test_request_clock_is_independent_of_prompt_text(tmp_path, text, when):
    rows = setup_run(tmp_path, source="acp_otel")
    rows[0]["timestamp"] = moment(when)
    rows[0]["data"]["payload"]["messages"][0]["content"] = text
    lines(tmp_path / "network.jsonl", rows)
    doc = stored_document(build_export(tmp_path)[0].document, tmp_path)
    assert doc["schema_version"] == "ATIF-v1.8"
    Trajectory.model_validate(doc)
    steps = doc["steps"]
    assert [s["step_id"] for s in steps] == list(range(1, len(steps) + 1))
    first = next(s for s in steps if s.get("tool_calls"))
    assert first["timestamp"] == moment(when)
    assert steps[0]["source"] == ("user" if when >= 1 else "agent")
    assert first["extra"]["abb"]["timing"]["basis"] == "network_request"


def test_previous_builder_retains_estimated_network_clock(tmp_path):
    from agentbench.trajectory.atif.assembler import assemble_atif
    from agentbench.trajectory.atif.hierarchy import resolve_hierarchy
    from agentbench.trajectory.atif.reader import read_evidence
    setup_run(tmp_path, source="acp_otel")
    bundle = read_evidence(tmp_path, builder_version=27)
    doc = assemble_atif(bundle, resolve_hierarchy(bundle), {"builder_version": 27, "agent_revision": "fixture"})
    assert doc.steps[0].timestamp == moment(.9)
    assert not any("model_input_delta" in (s.extra or {}).get("abb", {}) for s in doc.steps)


@pytest.mark.parametrize("alter", [False, True])
def test_history_kept_at_receiving_step_without_inventing_execution(tmp_path, alter):
    rows = without_receipt(tmp_path)
    if alter:
        rows[2]["data"]["payload"]["messages"][1]["tool_calls"][0]["function"]["arguments"] = '{"x":2}'
        lines(tmp_path / "network.jsonl", rows)
    result, _ = build_export(tmp_path)
    doc = stored_document(result.document, tmp_path)
    _, emitter, reader = doc["steps"]
    assert not emitter.get("observation") and result.validation["observed_tools"] == 0
    entry, = reader["extra"]["abb"]["model_input_delta"]
    assert entry["content"] == "42" and entry["role"] == "tool"
    refs = emitter["tool_calls"][0].get("extra", {}).get("abb", {}).get("model_result_refs")
    if alter:
        assert "source_step_id" not in entry and not refs
    else:
        assert entry["source_step_id"] == 2
        assert refs == [{"step_id": 3, "message_index": 2}]


def test_context_changes_and_inline_images():
    seen = set()
    message = {"role": "tool", "tool_call_id": "t", "content": "original"}
    request = {"messages": [message, {"role": "user", "content": [
        {"type": "text", "text": "program result"}, {"type": "image_url", "image_url": "data:image/jpeg;base64,AAA"}]}]}
    assert [e["content"] for e in delta(request, seen)] == ["original", "program result"]
    assert not list(delta(request, seen))
    message["content"] = "[context removed]"
    assert [e["content"] for e in delta(request, seen)] == ["[context removed]"]


def test_unattributed_pair_needs_unique_run_scoped_evidence(tmp_path):
    bundle = SimpleNamespace(root=tmp_path, run={"run_id": "a"}, snapshot={"network.jsonl": ""},
        coverage={"model_responses": {"file": "network.jsonl", "unmatched_lines": [2]}})
    rows = [{"event": "llm_request", "run_id": "a", "data": {"call_id": "n", "payload": {
        "messages": [{"role": "tool", "tool_call_id": "t", "content": "search result"}]}}},
        {"event": "llm_response", "run_id": "a", "data": {"call_id": "n", "status": 200, "payload": response("ok")}}]
    lines(tmp_path / "network.jsonl", rows)
    pair, = wire_supplement(bundle)
    assert pair["owner"] == "unknown" and pair["model_input_delta"][0]["content"] == "search result"
    lines(tmp_path / "network.jsonl", rows + rows)
    assert not wire_supplement(bundle)
    rows[0]["run_id"] = "b"
    lines(tmp_path / "network.jsonl", rows)
    assert not wire_supplement(bundle)
