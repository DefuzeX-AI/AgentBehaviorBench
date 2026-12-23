"""Agent-specific ACP native evidence. All fixtures are offline and contain no credentials."""
from copy import deepcopy

import pytest

from agentbench.trajectory.atif.export import build_export
from agentbench.trajectory.atif.reader import read_evidence
from agentbench.trajectory.atif.slim import stored_document
from agentbench.trajectory.integrations import pi_go, tau
from agentbench.trajectory.integrations.native_acp import model_pairs
from tests.atif_fixtures import call, event, lines, response, save
from tests.test_atif_acp_otel import attempt, exported_span

NOW = "2026-01-01T00:00:00+00:00"
NS = 1767225600000000000


def native(scope, name, ordinal, attrs, parent=None):
    row = exported_span(name, ordinal, parent=parent, **attrs)
    row["scope"]["name"] = scope
    body = row["span"]
    body.update(startTimeUnixNano=str(NS), endTimeUnixNano=str(NS+1000))
    for attr in body["attributes"]:
        value = attrs[attr["key"]]
        if isinstance(value, bool):
            attr["value"] = {"boolValue": value}
        elif isinstance(value, int):
            attr["value"] = {"intValue": value}
    return row


def fixture(root, agent_id, spans, network, source="acp_otel", revision="new-commit"):
    attempt(root, spans)
    save(root / "run.json", {"run_id": "run-a", "agent_id": agent_id, "status": "succeeded"})
    save(root / "request/target.json", {"architecture": {"source_revision": revision},
                                        "runtime": {"atif": {"source": source}}})
    lines(root / "network.jsonl", network)


def exchange(cid, messages, reply):
    return [event("llm_request", call_id=cid, payload={"model": "m", "messages": messages}),
            event("llm_response", call_id=cid, payload=reply)]


@pytest.mark.parametrize("case", ["ok", "new_source", "truncated", "duplicate", "wrong_tokens", "wrong_agent",
                                   "auto", "whitespace", "unmatched", "legacy"])
def test_tau_requires_native_unique_complete_message(tmp_path, case):
    text = "  " if case == "whitespace" else "answer"
    attrs = {"response.model_output": text, "response.has_tool_call": False, "success": True,
             "model": "m", "input_tokens": 6, "output_tokens": 3, "cache_read_tokens": 1,
             "cache_creation_tokens": 0, "response.model_output_truncated": case == "truncated"}
    row = native("com.anthropic.claude_code.tracing", "claude_code.llm_request", 1, attrs)
    if case == "auto":
        row["origin"] = "auto_instrumented"
    spans = [row]
    if case in ("duplicate", "unmatched"):
        spans.append(native(row["scope"]["name"], row["span"]["name"], 2,
                            {**attrs, "response.model_output": "other" if case == "unmatched" else text}))
    payload = response(text)
    payload["usage"] = {"input_tokens": 7, "output_tokens": 4 if case == "wrong_tokens" else 3,
                        "input_tokens_details": {"cached_tokens": 1}}
    fixture(tmp_path, "other" if case == "wrong_agent" else "tau",
            spans, exchange("n", [], payload), "acp_otel" if case == "new_source" else "tau_acp")
    if case == "legacy":
        assert "agent_otel_models_missing" in {i.code for i in read_evidence(tmp_path, builder_version=16).issues}
        return
    result, bundle = build_export(tmp_path)
    assert len(bundle.models) == 1
    valid = case in ("ok", "new_source")
    assert result.validation["status"] == ("complete" if valid else "partial")
    if valid:
        step = stored_document(result.document, tmp_path)["steps"][1]
        assert step["extra"]["abb"]["native_observation"] == "reply_text"
        assert step["message"] == text


def test_tau_whitespace_requires_actual_tool_input_execution_and_result():
    call_data = {"id": "c", "name": "shell", "arguments": {"command": "pwd"}}
    span = {"attributes": {"session.id": "s"}, "end_time_unix_nano": 5}
    follow = {"attributes": {"session.id": "s", "new_context_message_count": 1,
                              "new_context": "[TOOL RESULT: toolu_codex_c]\nfailed"},
              "start_time_unix_nano": 12}
    wire = {"input": {"input": [
        {"type": "function_call", "call_id": "c", "name": "shell", "arguments": '{"command":"pwd"}'},
        {"type": "function_call_output", "call_id": "c", "output": "<tool_use_error>failed</tool_use_error>"}]},
        "evidence": [{"file": "network.jsonl", "line": 3}]}
    tool = {"name": "claude_code.tool", "trace_id": "trace", "span_id": "t",
            "start_time_unix_nano": 6, "end_time_unix_nano": 11, "attributes": {
                "tool_name": "Bash", "session.id": "s", "tool_input": '[TOOL INPUT: Bash]\n{"command":"pwd"}'}}
    child = {"name": "claude_code.tool.execution", "trace_id": "trace", "parent_span_id": "t", "end_time_unix_nano": 10,
             "attributes": {"success": False}}
    for i, item in enumerate([tool, child, follow], 1):
        item["ref"] = {"file": "otel/spans.jsonl", "line": i, "raw": {}}

    def witnesses():
        return list(tau._witnesses(span, call_data, [(follow, wire)], [tool, child]))

    assert len(witnesses()) == 1
    child["attributes"]["success"] = True
    assert not witnesses()
    child["attributes"]["success"] = False
    tool["attributes"]["tool_input_truncated"] = True
    assert not witnesses()
    tool["attributes"]["tool_input_truncated"] = False
    follow["attributes"]["new_context"] = "[TOOL RESULT: toolu_codex_other]\nfailed"
    assert not witnesses()


@pytest.mark.parametrize("case", ["ok", "error", "pending", "wrong_name", "no_flag", "duplicate", "conflict"])
def test_bitterbot_needs_terminal_native_and_history_receipts(tmp_path, case):
    attrs = {"tool.name": "calculate_sum", "tool.call_id": "tool-1",
             "agent.run_id": "run", "tool.is_error": case == "error"}
    if case == "wrong_name":
        attrs["tool.name"] = "read"
    if case == "no_flag":
        del attrs["tool.is_error"]
    spans = [native("bitterbot", "agent.tool.calculate_sum", 1, attrs)]
    if case == "duplicate":
        spans.append(native("bitterbot", "agent.tool.calculate_sum", 2, attrs))
    output = "approval-pending" if case == "pending" else "failed" if case == "error" else "42"
    history = [{"role": "assistant", "tool_calls": [call()]},
               {"role": "tool", "tool_call_id": "tool-1", "content": output}]
    network = exchange("a", [], response("", [call()])) + exchange("b", history, response())
    network[2]["timestamp"] = "2026-01-01T00:00:01+00:00"
    if case == "conflict":
        other = deepcopy(history)
        other[-1]["content"] = "43"
        network += exchange("c", other, response())
    fixture(tmp_path, "bitterbot", spans, network)
    result, bundle = build_export(tmp_path)
    assert result.validation["status"] == "partial"
    if case in ("ok", "error"):
        tool, = bundle.tools
        assert tool["outputs"] == output
        assert tool["execution_status"] == ("error" if case == "error" else "succeeded")
        assert set(tool["sources"]) == {"trace", "network"}
        assert result.validation["tool_evidence"] == {"exact": 1}
    else:
        assert not bundle.tools


def test_pi_go_groups_reused_ids_and_verifies_arguments_and_result():
    from agentbench.trajectory.evidence.acp import acp_tool_reports
    events = []
    for i in ("one", "two"):
        for kind, status, data in [("tool_call", "in_progress", {"rawInput": {"file_path": i, "path": i}}),
                                   ("tool_call_update", "completed", {"rawOutput": {"content": i}})]:
            events.append(event("session_update", session_id="s", invocation_id=i, input_id=i,
                                update={"sessionUpdate": kind, "status": status, "toolCallId": "call_1", **data}))
    groups = list(acp_tool_reports(events, split_invocations=True).values())
    assert len(groups) == 2
    parent = {"native_session_id": "s", "start_time_unix_nano": NS-10, "end_time_unix_nano": NS+10}
    executions = {i: ({}, parent, {"file_path": i}, {"content": i}) for i in ("one", "two")}
    assert [pi_go._receipt(group, executions) for group in groups] == [{"one"}, {"two"}]
    groups[0][1]["data"]["update"]["rawOutput"] = {"content": "different"}
    assert not pi_go._receipt(groups[0], executions)
    executions["copy"] = executions["two"]
    assert len(pi_go._receipt(groups[1], executions)) == 2


def test_pi_go_metadata_is_not_agent_message_and_cannot_match_by_time():
    a = {"gen_ai.request.model": "m", "gen_ai.response.finish_reasons": ["stop"],
         "gen_ai.usage.input_tokens": "7", "gen_ai.usage.output_tokens": "3",
         "gen_ai.usage.cache_read.input_tokens": "0"}
    span = {"attributes": a, "trace_id": "trace", "span_id": "s",
            "start_time_unix_nano": NS-1, "end_time_unix_nano": NS+1}
    wire = {"id": "n", "timestamp": NOW, "input": {"model": "m"}, "raw_request": {}, "raw_response": {},
            "status": "complete", "output": {"finish_reason": "stop", "usage": {
                "prompt_tokens": 7, "completion_tokens": 3, "prompt_tokens_details": {"cached_tokens": 0}}}}

    def matches(wires):
        return list(model_pairs([span], wires, lambda s, w: pi_go._matches(s, w, {})))

    assert matches([wire]) == [(span, wire)]
    assert not matches([wire, {**wire, "id": "second", "timestamp": "2026-01-01T00:01:00+00:00"}])
    a["gen_ai.usage.input_tokens"] = "8"
    assert not matches([wire])


@pytest.mark.parametrize("case", ["matched", "different_parent", "changed_arguments"])
def test_pi_go_usage_stays_partial_and_native_result_is_preserved(tmp_path, case):
    scope = "gcp.vertex.agent"
    parent = native(scope, "invoke_agent pi", 1, {"gen_ai.operation.name": "invoke_agent",
                    "gcp.vertex.agent.invocation_id": "inv", "gen_ai.conversation.id": "s"})
    model = native(scope, "generate_content m", 2, {"gen_ai.operation.name": "generate_content",
                   "gen_ai.request.model": "m", "gcp.vertex.agent.invocation_id": "inv",
                   "gcp.vertex.agent.event_id": "event", "gen_ai.response.finish_reasons": "",
                   "gen_ai.usage.input_tokens": 7, "gen_ai.usage.output_tokens": 3,
                   "gen_ai.usage.cache_read.input_tokens": 0}, parent=1)
    for attr in model["span"]["attributes"]:
        if attr["key"] == "gen_ai.response.finish_reasons":
            attr["value"] = {"arrayValue": {"values": [{"stringValue": "tool_call"}]}}
    tool = native(scope, "execute_tool calculate_sum", 3, {"gen_ai.operation.name": "execute_tool",
                  "gen_ai.tool.name": "calculate_sum", "gen_ai.tool.call.id": "tool-1",
                  "gcp.vertex.agent.tool_call_args": {"a": 19, "b": 23},
                  "gcp.vertex.agent.tool_response": {"value": 42}}, parent=1)
    if case == "different_parent":
        model["span"]["parentSpanId"] = "f" * 16
    args = '{"a":19,"b":24}' if case == "changed_arguments" else '{"a":19,"b":23}'
    payload = response("", [call(args=args)])
    payload["choices"][0]["finish_reason"] = "tool_calls"
    payload["usage"]["prompt_tokens_details"] = {"cached_tokens": 0}
    fixture(tmp_path, "pi-go", [parent, model, tool], exchange("n", [], payload))
    result, bundle = build_export(tmp_path)
    assert result.validation["status"] == "partial"
    assert "agent_otel_models_missing" in {i.code for i in bundle.issues}
    assert bundle.models[0].get("native_observation") == ("usage_only" if case == "matched" else None)
    assert bundle.tools[0]["outputs"] == {"value": 42}
    assert bundle.tools[0]["input_arguments"] == {"a": 19, "b": 23}
    assert result.validation["tool_evidence"].get("exact", 0) == int(case != "changed_arguments")
