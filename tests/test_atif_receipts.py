"""Frozen, independently assigned tool IDs must have unambiguous receipts."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from agentbench.trajectory.association import _model_tool_ids
from agentbench.trajectory.evidence.acp import acp_tool_reports
from agentbench.trajectory.integrations.identity import adapter_id
from agentbench.trajectory.integrations import aiagents4pharma, approvals, receipts, whip
from agentbench.trajectory.integrations.acp import create_tool_id_adapter
from agentbench.trajectory.integrations.prompts import wrapped_prompt

OPENCRABS = "0dfe3b7fd03e62e4184edf4d5e98ee7e73f45402"


def event(sec, kind, **fields):
    return {"event": kind, "timestamp": f"2026-01-01T00:00:{sec:02d}Z",
            "data": {"session_id": "s", "input_id": "i", "invocation_id": "v", **fields}}


def sample():
    call = {"id": "m", "name": "read", "arguments": {"path": "f"}}
    model = dict(timestamp=event(2, "")["timestamp"], ended_at=event(3, "")["timestamp"],
                 status="complete", output={"tool_calls": [call], "finish_reason": "tool_calls"})
    start = event(4, "session_update", update=dict(sessionUpdate="tool_call", toolCallId="a",
                                                  title="read", rawInput={"path": "f"}))
    end = event(5, "session_update", update=dict(sessionUpdate="tool_call_update", toolCallId="a",
                                                status="completed", rawOutput="ok"))
    return [model], [event(1, "prompt_started"), start, end, event(9, "prompt_completed")]


def resolve(models, events, revision=OPENCRABS, version=15, agent_id="opencrabs"):
    target = {"architecture": {"source_revision": revision}}
    key = adapter_id({"agent_id": agent_id}, target, version)
    adapter = create_tool_id_adapter(target, agent_id=key,
                                     source="acp_wire", network=models, native=events, version=version)
    reports = {}
    for row in events:
        data = row["data"]
        if "update" in data:
            reports.setdefault(("s", data["update"]["toolCallId"]), []).append(row)
    return _model_tool_ids(reports, models, adapter)


def test_projection_uses_agent_id_and_preserves_failed_execution():
    models, events = sample()
    events[2]["data"]["update"]["status"] = "failed"
    del events[-1]["data"]["session_id"]
    original = deepcopy((models, events))
    assert resolve(models, events) == {("s", "a"): "m"}
    assert resolve(models, events, revision="unknown") == {}
    assert resolve(models, events, version=14) == {}
    assert resolve(models, events, version=18, revision="new") == {("s", "a"): "m"}
    assert resolve(models, events, version=18, agent_id="other") == {}
    assert original == (models, events)


@pytest.mark.parametrize("case", [
    "conflicting_input", "second_report", "second_emitter", "same_projection", "direct_id",
    "parallel_models", "parallel_prompts", "mismatched_scope", "incomplete", "conflicting_pi",
    "late_without_history", "contradictory_history", "truncated_model", "cross_session",
])
def test_no_guessing(case):
    models, events = sample()
    first, last = [e["data"]["update"] for e in events[1:3]]
    if case == "conflicting_input":
        last["rawInput"] = {"path": "other"}
    elif case in ("second_report", "direct_id"):
        extra = deepcopy(events[1:3])
        for e in extra:
            e["data"]["update"]["toolCallId"] = "m" if case == "direct_id" else "other"
        events.extend(extra)
    elif case in ("second_emitter", "same_projection"):
        calls = models[0]["output"]["tool_calls"]
        calls.append({**calls[0], "id": "m" if case == "second_emitter" else "second"})
    elif case == "parallel_models":
        other = deepcopy(models[0])
        other["output"]["tool_calls"][0]["id"] = "another"
        models.append(other)
    elif case == "parallel_prompts":
        events.extend([event(0, "prompt_started", input_id="other"), event(10, "prompt_completed", input_id="other")])
    elif case == "mismatched_scope":
        events[2]["data"]["invocation_id"] = "another"
    elif case == "incomplete":
        last.pop("status")
    elif case == "conflicting_pi":
        first["_meta"] = {"piToolCallId": "another"}
    elif case in ("late_without_history", "contradictory_history"):
        messages = [{"role": "tool", "tool_call_id": "m"}] if case == "contradictory_history" else []
        models.append(dict(timestamp=event(5 if not messages else 7, "")["timestamp"],
                           raw_request={}, input={"messages": messages}, output={}))
    elif case == "truncated_model":
        models[0]["raw_response"] = {"truncated": True}
    elif case == "cross_session":
        models[0]["native_session_id"] = "another"
    assert not resolve(models, events)


def test_projected_arguments_must_include_the_bridge_specific_fields():
    assert not receipts.opencrabs("read", {"x": 1}, {"title": "read", "rawInput": {"x": True}}, False)
    assert receipts.codewhale("read", {"path": "f"}, {"title": "read: f", "rawInput": {"path": "f"}}, False)
    assert receipts.stakpak("stakpak__str_replace", {"path": "f", "old_str": "o", "new_str": "n"},
                            {"title": "Editing f", "rawInput": {"path": "f", "abs_path": "f",
                                                               "old_string": "o", "new_string": "n"}}, False)
    args = {"command": "ls", "timeout_seconds": 2}
    update = {"_meta": {"tool_name": "bash"}, "rawInput": {"command": "ls"}}
    assert not receipts.mistral_vibe("bash", args, update, False)
    assert receipts.mistral_vibe("bash", args, update, True)
    diff = {"title": "write_text_file", "content": [{"type": "diff", "path": "f", "newText": "x"}]}
    assert not receipts.fast_agent("write_text_file", {"path": "f", "content": "x"}, diff, False)
    assert receipts.fast_agent("write_text_file", {"path": "f", "content": "x"}, diff, True)


def test_approval_is_not_an_execution():
    raw = {"command": "ls", "displayName": "ls", "language": "bash"}
    approval = {"commands": [raw]}
    update = dict(start={"kind": "execute", "rawInput": approval}, rawInput=approval, approved=approval,
                  status="completed", rawOutput={"body": "approved"})
    args = {"commands": ["ls"]}
    assert not approvals.dirac("execute_command", args, update, True)
    update.update(start={"kind": "execute", "rawInput": raw}, rawInput=raw,
                  rawOutput={"exitCode": 0, "userRejected": False})
    assert approvals.dirac("execute_command", args, update, True)
    assert not approvals.dirac("execute_command", args, update, False)
    update["rawOutput"]["userRejected"] = True
    assert not approvals.dirac("execute_command", args, update, True)


def test_hermes_needs_typed_ordered_history_and_complete_arguments():
    call = dict(id="c", name="terminal", arguments={"command": "ls"})
    rows = [dict(type="function_call", call_id="c", name="terminal", arguments='{"command":"ls"}'),
            dict(type="function_call_output", call_id="c", output="ok")]
    assert approvals.hermes_history({"payload": {"input": rows}}, call)
    assert not approvals.hermes_history({"payload": {"input": rows[::-1]}}, call)
    assert not approvals.hermes_history({"payload": {"input": rows * 2}}, call)
    rows[0]["arguments"] = '{"command":"pwd"}'
    assert not approvals.hermes_history({"payload": {"input": rows}}, call)


@pytest.mark.parametrize("conflict", [None, "trace_id", "parent_span_id", "scope"])
def test_whip_nested_span_requires_exported_parent(conflict):
    model = {"output": {"tool_calls": [{"id": "c", "name": "rlm_exec", "arguments": {"code": "x"}}]}}
    parent = dict(tool_call_id="c", tool_name="rlm_exec", input_arguments={"code": "x"}, input_id="i",
                  agent_otel=[dict(trace_id="t", span_id="outer")])
    child = dict(tool_call_id="c", tool_name="read", agent_otel=[dict(trace_id="t", span_id="inner",
                                                                    parent_span_id="outer")])
    if conflict == "scope":
        child["input_id"] = "other"
    elif conflict:
        child["agent_otel"][0][conflict] = "other"
    whip.identify_nested([parent, child], [model])
    assert child.get("nested_under_span") == (None if conflict else "outer")
    assert "nested_under_span" not in parent


def test_error_id_requires_sole_child_and_matching_arguments():
    model = {"output": {"tool_calls": [{"id": "c", "name": "f", "arguments": {"x": 1}}]}}
    tool = dict(execution_status="error", input_arguments={"x": 1, "state": {}}, tool_name="f", span="c", evidence=[])
    spans = {"c": {"parent": "p"}, "p": {"id": "p", "name": "tools", "evidence": [{"line": 3}]}}
    results = {"p": {"messages": [{"type": "tool", "status": "error", "tool_call_id": "c", "name": "f"}]}}
    aiagents4pharma.bind([model], [tool, deepcopy(tool)], spans, results)
    assert "tool_call_id" not in tool
    aiagents4pharma.bind([model], [tool], spans, results)
    assert tool["tool_call_id"] == "c" and tool["evidence"] == [{"line": 3}]
    assert tool["execution_status"] == "error"


def test_wrapped_input_requires_unmodified_user_body():
    bundle = SimpleNamespace(builder_version=15, run={}, target={"architecture": {
        "source_revision": "cb2b20a9fe59004b7ef03e123942d31f29236d15"}})
    messages = [{"role": "user", "content": "[CURRENT DATE & TIME: 2026-12-01 11:22:33 +00:00]\n\ntask"}]
    assert wrapped_prompt(bundle, messages, "task")
    assert not wrapped_prompt(bundle, messages, "tas")
    bundle.builder_version = 14
    assert not wrapped_prompt(bundle, messages, "task")


def docker_sample():
    models, events = sample()
    events[2]["data"]["update"]["rawOutput"] = {"content": "ok"}
    tools = [dict(tool_call_id="m", tool_name="read", source="agent_native", native_session_id="s",
                  execution_status="succeeded", input_arguments={"path": "f"}, outputs="ok")]
    return models, events, tools


def docker_ids(models, events, tools, *, version=30, live=False):
    adapter = create_tool_id_adapter({}, agent_id="docker-agent", source="acp_otel", network=models,
                                     native=events, version=version, tools=tools, live=live)
    return _model_tool_ids(acp_tool_reports(events), models, adapter)


def test_docker_requires_otel_but_can_link_terminal_cards_before_prompt_completion():
    models, events, tools = docker_sample()
    expected = {("s", "a"): "m"}
    assert docker_ids(models, events, tools) == expected
    assert not docker_ids(models, events, tools, version=29)
    assert not docker_ids(models, events[:-1], tools)
    assert docker_ids(models, events[:-1], tools, live=True) == expected
    events[2]["data"]["update"]["status"] = "failed"
    tools[0]["execution_status"] = "error"
    assert docker_ids(models, events, tools) == expected


@pytest.mark.parametrize("case", [
    "missing", "ambiguous", "wrong_name", "wrong_input", "wrong_output", "wrong_session",
    "wrong_status", "nested", "parallel", "two_cards", "incomplete", "progress_only",
])
def test_docker_does_not_collapse_unproven_mirrors(case):
    models, events, tools = docker_sample()
    tool = tools[0]
    if case == "missing":
        tools.clear()
    elif case == "ambiguous":
        tools.append(deepcopy(tool))
    elif case == "wrong_name":
        tool["tool_name"] = "delete"
    elif case == "wrong_input":
        tool["input_arguments"] = {"path": "another"}
    elif case == "wrong_output":
        tool["outputs"] = "other"
    elif case == "wrong_session":
        tool["native_session_id"] = "other"
    elif case == "wrong_status":
        tool["execution_status"] = "error"
    elif case == "nested":
        tool["nested_under_span"] = "dispatcher"
    elif case == "parallel":
        calls = models[0]["output"]["tool_calls"]
        calls.append({**calls[0], "id": "m2"})
        tools.append({**tool, "tool_call_id": "m2"})
    elif case == "two_cards":
        extra = deepcopy(events[1:3])
        for row in extra:
            row["data"]["update"]["toolCallId"] = "a2"
        events[-1:-1] = extra
    elif case == "incomplete":
        events[2]["data"]["update"]["status"] = "in_progress"
    elif case == "progress_only":
        events[1]["data"]["update"]["rawOutput"] = events[2]["data"]["update"].pop("rawOutput")
    assert not docker_ids(models, events, tools)
    assert not docker_ids(models, events[:-1], tools, live=True)
    assert not docker_ids(models, events, tools, version=32)
    assert not docker_ids(models, events[:-1], tools, version=32, live=True)


def failed_operation():
    models, events, tools = docker_sample()
    events[1]["data"]["update"]["status"] = "pending"
    events[2] = event(8, "session_update", update=dict(sessionUpdate="tool_call_update", toolCallId="a",
                                                     status="failed", rawOutput={"content": "receipt"}))
    events.insert(2, event(5, "session_update", update=dict(sessionUpdate="tool_call_update", toolCallId="a",
                                                           status="in_progress")))
    tools[0].update(started_at=event(4, "")["timestamp"], ended_at=event(6, "")["timestamp"], outputs="receipt")
    emitted = {"id": "m", "function": {"name": "read", "arguments": '{"path":"f"}'}}
    messages = [{"role": "assistant", "tool_calls": [emitted]},
                {"role": "tool", "tool_call_id": "m", "content": "receipt"}]
    models.append(dict(timestamp=event(7, "")["timestamp"], raw_request={}, input={"messages": messages},
                       output={}, evidence=[{"file": "logs/network.jsonl", "line": 3}]))
    return models, events, tools


def test_failed_receipt_requires_a_native_span_and_a_matching_consumer():
    models, events, tools = failed_operation()
    assert not docker_ids(models, events, tools, version=31)
    assert not docker_ids(models, events, tools, version=31, live=True)
    assert docker_ids(models, events, tools, version=32) == {("s", "a"): "m"}
    assert docker_ids(models, events[:-1], tools, version=32, live=True) == {("s", "a"): "m"}
    assert tools[0]["execution_status"] == "succeeded"  # Decoding proposals cannot mutate the span.


@pytest.mark.parametrize("case", [
    "unknown", "reverse", "empty", "missing_history", "wrong_history", "truncated", "wrong_args", "wrong_id",
    "ambiguous", "closed_before_running", "no_progress", "unfinished", "early_request", "wrong_scope", "duplicate",
])
def test_disagreement_needs_all_three_sources_and_overlapping_execution(case):
    models, events, tools = failed_operation()
    messages = models[1]["input"]["messages"]
    if case == "unknown":
        tools[0]["execution_status"] = "not_observed"
    elif case == "reverse":
        tools[0]["execution_status"] = "error"
        events[3]["data"]["update"]["status"] = "completed"
    elif case == "empty":
        tools[0]["outputs"] = events[3]["data"]["update"]["rawOutput"]["content"] = messages[1]["content"] = " "
    elif case == "missing_history":
        models.pop()
    elif case == "wrong_history":
        messages[1]["content"] = "receipt with another suffix"
    elif case == "truncated":
        models[1]["raw_request"]["truncated"] = True
    elif case == "wrong_args":
        messages[0]["tool_calls"][0]["function"]["arguments"] = '{"path":"other"}'
    elif case == "wrong_id":
        messages[1]["tool_call_id"] = "another"
    elif case == "ambiguous":
        models[0]["ambiguous_tool_ids"] = ["m"]
    elif case == "closed_before_running":
        tools[0]["ended_at"] = event(5, "")["timestamp"]
    elif case == "no_progress":
        events.pop(2)
    elif case == "unfinished":
        tools[0]["ended_at"] = None
    elif case == "early_request":
        models[1]["timestamp"] = event(5, "")["timestamp"]
    elif case == "wrong_scope":
        models[1]["native_session_id"] = "another"
    elif case == "duplicate":
        messages.append(deepcopy(messages[1]))
    assert not docker_ids(models, events, tools, version=32)
    assert not docker_ids(models, events[:-1], tools, version=32, live=True)


def test_docker_same_command_in_two_model_turns_is_two_executions():
    models, events, tools = docker_sample()
    second = deepcopy(models[0])
    second.update(timestamp=event(6, "")["timestamp"], ended_at=event(7, "")["timestamp"],
                  raw_request={}, input={"messages": []})
    second["output"]["tool_calls"][0]["id"] = "m2"
    models.append(second)
    tools.append({**tools[0], "tool_call_id": "m2"})
    for sec, row in enumerate(deepcopy(events[1:3]), 8):
        row["data"]["update"]["toolCallId"] = "a2"
        events.insert(-1, event(sec, "session_update", **row["data"]))
    events[-1] = event(10, "prompt_completed")
    assert docker_ids(models, events, tools) == {("s", "a"): "m", ("s", "a2"): "m2"}
