"""Inventories follow the model request independently of actual tool calls."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from harbor.models.trajectories import Trajectory

from agentbench.trajectory.association import merge
from agentbench.trajectory.atif.assembler import assemble_atif
from agentbench.trajectory.atif.export import build_export
from agentbench.trajectory.atif.hierarchy import resolve_hierarchy
from agentbench.trajectory.atif.reader import read_evidence
from agentbench.trajectory.atif.slim import stored_document
from agentbench.trajectory.atif.sources.response_coverage import check_responses
from agentbench.trajectory.atif.tool_sets import ToolSets, check_tool_sets, resolve_tools
from agentbench.trajectory.atif.wire_supplement import wire_supplement
from tests.atif_fixtures import lines, response
from tests.test_atif_acp_wire import setup_run
from tests.test_atif_merge import traced, wired


def test_stored_inventory_preserves_full_schema_without_repeating_it(tmp_path):
    rows = setup_run(tmp_path)
    tools = rows[0]["data"]["payload"]["tools"]
    tools[0]["function"].update(description="A long definition ☀", parameters={
        "type": "object", "properties": {"a": {"type": ["integer", "null"], "default": None}},
        "examples": [{"file": "example.txt", "line": 31}]})
    rows[2]["data"]["payload"]["tools"] = deepcopy(tools)
    lines(tmp_path / "network.jsonl", rows)
    result, _ = build_export(tmp_path)
    doc = stored_document(result.document, tmp_path)
    assert doc["schema_version"] == "ATIF-v1.8"
    assert doc["extra"]["abb"]["tool_sets"] == {"T1": tools}
    user, first, second = doc["steps"]
    assert "tools_ref" not in user["extra"]["abb"]
    assert first["tool_calls"] and "tool_calls" not in second
    for step in (first, second):
        holder = step["extra"]["abb"]
        assert holder["tools_ref"] == "T1" and "tools" not in holder
        assert resolve_tools(doc, holder) == tools
        resolve_tools(doc, holder).clear()
    assert Trajectory.model_validate(doc).to_json_dict() == doc


def test_absent_truncated_and_empty_inputs_are_distinct():
    sets = ToolSets()
    holders = [{} for _ in range(5)]
    for target, request in zip(holders, [{}, {"tools": None}, {"tools": []}, {"tools": []}, {"tools": []}]):
        sets.attach_model(target, {"input": request, "raw_request": {"truncated": target is holders[-1]}})
    assert holders == [{}, {}, {"tools_ref": "T1"}, {"tools_ref": "T1"}, {}]
    assert sets.values == {"T1": []}


def test_dynamic_lists_change_with_description_arguments_and_order():
    sets = ToolSets()
    a = {"name": "a", "description": "first", "input_schema": {"type": "object"}}
    b = {"name": "b"}
    seq = [[a, b], [b, a], [{**a, "description": "new"}, b],
           [{**a, "input_schema": {}}, b], [dict(reversed(list(a.items()))), b]]
    holders = [{} for _ in seq]
    for holder, tools in zip(holders, seq):
        sets.attach(holder, tools)
    assert [h["tools_ref"] for h in holders] == ["T1", "T2", "T3", "T4", "T1"]
    doc = {"extra": {"abb": {"tool_sets": sets.values, "unassigned_records": [holders[3]]}},
           "subagent_trajectories": [{"steps": [{"extra": {"abb": h}} for h in holders[:3]]}]}
    check_tool_sets(doc)
    for holder, tools in zip(holders, seq):
        assert resolve_tools(doc, holder) == tools
    holders[2]["tools_ref"] = "T99"
    with pytest.raises(ValueError, match="Unresolved"):
        check_tool_sets(doc)


def test_paired_request_retains_wire_shape_without_modifying_span():
    native, wire = traced("n", 1, text="yes"), wired("w", 1.1, text="yes")
    native["input"] = {"tools": [{"name": "f"}]}
    wire["input"] = {"tools": [{"type": "function", "function": {"name": "f"}}]}
    merge([native], [], [wire], [])
    sets, holder = ToolSets(), {}
    sets.attach_model(holder, native)
    assert sets.values[holder["tools_ref"]] == wire["input"]["tools"]
    assert native["input"] == {"tools": [{"name": "f"}]}


def test_previous_builder_does_not_add_refs(tmp_path):
    setup_run(tmp_path)
    bundle = read_evidence(tmp_path, builder_version=28)
    doc = assemble_atif(bundle, resolve_hierarchy(bundle), {"builder_version": 28, "agent_revision": "test"})
    assert "tool_sets" not in doc.extra["abb"]
    assert not any("tools_ref" in (s.extra or {}).get("abb", {}) for s in doc.steps)


@pytest.mark.parametrize("case", ["exact", "tool_result", "other_run", "truncated", "different_schema", "other_prompt"])
def test_callback_suffix_needs_independent_evidence(tmp_path, case):
    tools = [{"type": "function", "function": {"name": "choose"}}]
    msg = {"role": "user", "content": "Choose a card"}
    tail = {"role": "tool", "content": deepcopy(tools[0])}
    if case == "tool_result":
        tail["tool_call_id"] = "real"
    if case == "different_schema":
        tail["content"]["function"]["description"] = "different"
    wire_msg = dict(msg, content="Different") if case == "other_prompt" else msg
    model = {"input": {"messages": [msg, tail]}, "output": {"text": "ok"}}
    b = SimpleNamespace(root=tmp_path, run={"run_id": "x"}, models=[model], builder_version=29,
                        coverage={}, issues=[], snapshot={"network.jsonl": ""})
    rows = [{"event": "llm_request", "run_id": "y" if case == "other_run" else "x", "data": {
        "truncated": case == "truncated", "call_id": "q", "payload": {"messages": [wire_msg], "tools": tools}}},
        {"event": "llm_response", "run_id": "x", "data": {"call_id": "q", "status": 200, "payload": response("other")}}]
    lines(tmp_path / "network.jsonl", rows)
    check_responses(b, tmp_path / "network.jsonl")
    if case == "exact":
        assert model["input"] == {"messages": [msg], "tools": tools}
        catalog = ToolSets()
        catalog.attach_model({}, model)
        pair, = wire_supplement(b, catalog)
        assert pair["tools_ref"] == "T1" and catalog.values == {"T1": tools}
    else:
        assert model["input"] == {"messages": [msg, tail]}


@pytest.mark.parametrize("status", [429, 503])
def test_http_error_retains_inventory_without_an_inference(tmp_path, status):
    tools = [{"name": "lookup"}]
    b = SimpleNamespace(root=tmp_path, run={"run_id": "r"}, snapshot={"network.jsonl": ""},
                        coverage={"model_responses": {"file": "network.jsonl", "unverifiable_lines": [2]}})
    rows = [{"event": "llm_request", "run_id": "r", "data": {"call_id": "x", "payload": {"tools": tools}}},
            {"event": "llm_response", "run_id": "r", "data": {"call_id": "x", "status": status}}]
    lines(tmp_path / "network.jsonl", rows)
    sets, failed = ToolSets(), []
    assert not wire_supplement(b, sets, failed)
    assert len(failed) == 1 and failed[0]["http_status"] == status
    assert sets.values[failed[0]["tools_ref"]] == tools
    assert "message" not in failed[0]
