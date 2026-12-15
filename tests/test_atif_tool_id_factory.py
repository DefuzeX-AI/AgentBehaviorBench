"""Tool ID protocol selection, independent evidence and frozen replay."""
import json

import pytest

from agentbench.trajectory.atif.export import build_export
from agentbench.trajectory.integrations.acp import create_tool_id_adapter
from tests.atif_fixtures import lines, save
from tests.test_atif_acp_wire import setup_run


@pytest.mark.parametrize("protocol,alias", [("kimi", "2:t"), ("tau", "toolu_codex_t")])
@pytest.mark.parametrize("conflict", [False, True])
def test_declared_protocol_requires_consistent_evidence(tmp_path, protocol, alias, conflict):
    setup_run(tmp_path)
    target = tmp_path / "request/target.json"
    frozen = json.loads(target.read_text())
    frozen["runtime"]["atif"]["tool_id_protocol"] = protocol
    save(target, frozen)
    path = tmp_path / "steps/0001/acp-events.jsonl"
    events = [json.loads(line) for line in path.read_text().splitlines()]
    for event in events[1:3]:
        update = event["data"]["update"]
        update["toolCallId"] = alias
        if conflict:
            update["_meta"] = {"piToolCallId": "other"}
    lines(path, events)
    result, bundle = build_export(tmp_path)
    tool, = bundle.tools
    if conflict:
        assert result.validation["status"] == "partial"
        assert tool["tool_call_id"] == alias
    else:
        assert result.validation["status"] == "complete"
        assert (tool["acp_tool_call_id"], tool["tool_call_id"]) == (alias, "t")


@pytest.mark.parametrize("source,protocol", [("acp_otel", "unknown"), ("acp_wire", []), ("tau_acp", "kimi")])
def test_invalid_or_incompatible_protocol_is_rejected(source, protocol):
    target = {"runtime": {"atif": {"tool_id_protocol": protocol}}}
    with pytest.raises(ValueError, match="protocol"):
        create_tool_id_adapter(target, source=source, network=[], version=14)


def test_legacy_replay_uses_only_its_source_protocol():
    target = {"runtime": {"atif": {"tool_id_protocol": "tau"}}}
    generic = create_tool_id_adapter(target, source="acp_wire", network=[], version=13)
    kimi = create_tool_id_adapter(target, source="kimi_acp", network=[], version=13)
    assert not generic.candidates("toolu_codex_t", [])
    assert kimi.candidates("3:t", []) == {"t"}
    assert not kimi.candidates("toolu_codex_t", [])
