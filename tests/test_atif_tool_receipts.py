"""Offline, cross-source evidence for calls without ordinary ACP tool cards."""
import json

import pytest

from agentbench.trajectory.atif.hierarchy import resolve_hierarchy
from agentbench.trajectory.atif.reader import TraceBuffer, read_evidence
from agentbench.trajectory.integrations.openinference import LANGCHAIN_JS_SCOPE
from tests.atif_fixtures import call, event, lines, response
from tests.test_atif_native_acp import exchange, fixture, native


def at(second, row):
    return dict(row, timestamp=f"2026-01-01T00:00:{second:02d}+00:00")


@pytest.mark.parametrize("case", ["ok", "arguments", "missing", "result", "duplicate", "legacy"])
def test_chain_error_requires_emission_and_matching_history(tmp_path, case):
    emitted = call()
    error = {"type": "constructor", "id": ["langchain_core", "messages", "ToolMessage"],
             "kwargs": {"name": "calculate_sum", "tool_call_id": "tool-1", "status": "error", "content": "offline"}}
    child = native(LANGCHAIN_JS_SCOPE, "calculate_sum", 1, {
        "openinference.span.kind": "TOOL", "input.value": {"a": 19, "b": 0 if case == "arguments" else 23}}, parent=2)
    child["span"]["status"] = {"code": 2}
    parent = native(LANGCHAIN_JS_SCOPE, "run", 2, {
        "openinference.span.kind": "CHAIN", "output.value": {"messages": [error]}})
    network = exchange("a", [], response("", [emitted]))
    if case == "duplicate":
        network += exchange("other", [], response("", [emitted]))
    if case != "missing":
        history = [{"role": "assistant", "tool_calls": [emitted]},
                   {"role": "tool", "tool_call_id": "tool-1", "content": "different" if case == "result" else "offline"}]
        network += [at(1, r) for r in exchange("b", history, response())]
    fixture(tmp_path, "unregistered", [child, parent], network)
    data = read_evidence(tmp_path, builder_version=33 if case == "legacy" else 34)
    tool, = data.tools
    if case == "ok":
        assert tool["tool_call_id"] == "tool-1" and tool["execution_status"] == "error"
        assert tool["outputs"] == "offline" and tool["input_arguments"] == {"a": 19, "b": 23}
        assert {ref["line"] for ref in tool["evidence"]} == {1, 2}
    else:
        assert not tool.get("tool_call_id") and not tool.get("outputs")


def evidence(tmp_path, agent, name, args, result, reports, case, effective=None, *,
             version=24, tools=None, later=()):
    emitted = call(args=json.dumps(args))
    emitted["function"]["name"] = name
    output = response("", [emitted])
    output["choices"][0]["finish_reason"] = "tool_calls"
    replay = dict(emitted, function={"name": name, "arguments": json.dumps(effective or args)})
    history = [{"role": "assistant", "tool_calls": [replay]},
               {"role": "tool", "tool_call_id": "tool-1", "content": result}]
    network = [at(1, r) for r in exchange("a", [], output)]
    if tools is not None:
        network[0]["data"]["payload"]["tools"] = tools
    if case == "history":
        history[1]["tool_call_id"] = "wrong"
    if case == "duplicate":
        reports += reports
    if case == "prior":
        network += [at(2, r) for r in exchange("prior", [], response())]
    network += [at(5, r) for r in exchange("b", history, response())]
    for i, content in enumerate(later):
        next_history = [history[0], dict(history[1], content=content)]
        network += [at(6, r) for r in exchange(f"later-{i}", next_history, response())]
    if case == "conflict":
        network += [at(6, r) for r in exchange("c", [history[0], dict(history[1], content="different")], response())]
    fixture(tmp_path, "another" if case == "agent" else agent, [], network)
    events = [at(0, event("prompt_started")), *reports, at(7, event("prompt_completed"))]
    for row in events:
        row["data"].update(input_id="input-1", invocation_id="inv", session_id="root-session")
    if case == "session":
        reports[0]["data"]["session_id"] = "different"
    if case == "scope":
        reports[0]["data"]["invocation_id"] = "different"
    lines(tmp_path / "steps/0001/acp-events.jsonl", events)
    return read_evidence(tmp_path, builder_version=23 if case == "legacy" else version)


@pytest.mark.parametrize("case", ["ok", "agent", "legacy", "history", "session", "scope", "conflict",
                                  "prior", "duplicate", "content", "count", "missing"])
def test_plan_requires_exact_state_and_result(tmp_path, case):
    todo = {"content": "test", "status": "pending"}
    entry = dict(todo, priority="medium")
    if case == "content":
        entry["content"] += "!"
    reports = [at(3, event("session_update", update={"sessionUpdate": "plan", "entries": [entry]}))]
    result = "Todo list updated: 1 task(s) (0 completed, 0 in progress, 1 pending)"
    data = evidence(tmp_path, "agentao", "todo_write", {"todos": [todo]}, result + ("!" if case == "count" else ""),
                    [] if case == "missing" else reports, case)
    assert len(data.tools) == int(case == "ok")
    if data.tools:
        tool = data.tools[0]
        assert tool["outputs"] == result and tool["tool_id_protocol"] == "agentao_plan"
        assert tool["started_at"] is None and tool["ended_at"] is None
        assert [r["line"] for r in tool["evidence"]] == [2, 3]


@pytest.mark.parametrize("case", ["ok", "wrong_id", "error", "summary", "late", "duplicate", "session", "inverted"])
def test_panwatch_requires_both_reports_and_matching_observation_time(tmp_path, case):
    name, args = "quote", {"symbol": "ABC"}
    result = {"ok": True, "summary": "quote", "observed_at": "2026-01-01T00:00:04Z"}
    shared = dict(call_id="tool-1", tool=name, name=name)
    start = dict(shared, arguments=args)
    end = dict(shared, **result, duration_ms=800)
    if case == "wrong_id":
        end["call_id"] = "other"
    if case == "error":
        end["ok"] = False
    if case == "summary":
        end["summary"] = "other"
    if case == "late":
        end["observed_at"] = "2026-01-01T00:00:06Z"
    reports = [at(3, event("stderr", text=f"id: 1\nevent: tool_call_start\ndata: {json.dumps(start)}\n\n")),
               at(6, event("stderr", text=f"id: 2\nevent: tool_result\ndata: {json.dumps(end)}\n\n"))]
    if case == "inverted":
        reports.reverse()
    data = evidence(tmp_path, "panwatch", name, args, json.dumps(result), reports, case)
    assert len(data.tools) == int(case == "ok")
    if data.tools:
        assert data.tools[0]["ended_at"] == result["observed_at"] and data.tools[0]["reported_duration_ms"] == 800


@pytest.mark.parametrize("version", [24, 35])
@pytest.mark.parametrize("case", ["ok", "duplicate", "history", "scope", "quality", "type", "snippet", "prose", "error"])
def test_webqa_preserves_original_screenshot_arguments(tmp_path, case, version):
    name, args = "mcp__browser__take_screenshot", {"pageId": 1}
    effective = dict(args, format="jpeg", quality=56 if case == "quality" else 55)
    if case == "type":
        effective["pageId"] = True
    prefix = "2026-01-01 00:00:03,555 - \x1b[1;32m    INFO\x1b[0m - [default] " if case != "prose" else ""
    marker = "tool_error" if case == "error" else "tool_result"
    reports = [at(3, event("stderr", text=f"{prefix}tool_call: {name} {json.dumps(args)}\n")),
               at(4, event("stderr", text=f"{prefix}{marker} [{name}]: screenshot saved\n"))]
    result = "screenshot\nsaved" if case != "snippet" else "other"
    data = evidence(tmp_path, "webqa-agent", name, args, result, reports, case, effective, version=version)
    assert len(data.tools) == int(case == "ok")
    if data.tools:
        assert data.tools[0]["input_arguments"] == args and data.tools[0]["executed_arguments"] == effective
        assert data.models[0]["output"]["tool_calls"][0]["arguments"] == args


@pytest.mark.parametrize("case", ["new_tool", "script", "inline", "old_builder", "undeclared",
                                  "preview", "changed_tail", "conflict", "placeholder", "wrong_length"])
def test_webqa_matches_declared_calls_and_preserves_first_result(tmp_path, case):
    name = "mcp__browser__evaluate_script" if case == "script" else "mcp__browser__inspect_widget"
    declared = "another" if case == "undeclared" else name
    tools = [{"type": "function", "function": {"name": declared, "parameters": {"type": "object"}}}]
    args = {"script": "x" * 240}
    preview = json.dumps(args)[:200] + "…"
    if case == "preview":
        preview = preview.replace("x", "y")
    effective = {"script": args["script"] + "!"} if case == "changed_tail" else args
    result = "Loaded\n## Latest page snapshot\n" + "text" * 100
    if case == "placeholder":
        result = "[snapshot removed to save context, was ~432 chars]"
    prefix = "2026-01-01 00:00:03,555 - INFO - [default] "
    reports = [at(3, event("stderr", text=f"{prefix}tool_call: {name} {preview}\n")),
               at(4, event("stderr", text=f"{prefix}tool_result [{name}]: " + result[:300].replace("\n", " ")))]
    later = []
    if case in ("script", "wrong_length"):
        marker = f"[snapshot removed to save context, was ~{len(result)} chars]"
        later = [marker, f"[snapshot removed to save context, was ~{len(marker)} chars]"]
        if case == "wrong_length":
            later[1] = "[snapshot removed to save context, was ~5 chars]"
    if case == "inline":
        later = ["Loaded\n[inline snapshot removed to save context]"]
    data = evidence(tmp_path, "webqa-agent", name, args, result, reports, case, effective,
                    version=34 if case == "old_builder" else 35, tools=tools, later=later)
    assert len(data.tools) == int(case in ("new_tool", "script", "inline"))
    if data.tools:
        assert data.tools[0]["input_arguments"] == args
        assert data.tools[0]["outputs"] == result


@pytest.mark.parametrize("cid", ["tool-1", "wrong"])
def test_webqa_screenshot_marker_must_describe_the_original_image(tmp_path, cid):
    name, args = "mcp__browser__take_screenshot", {"format": "jpeg", "quality": 55}
    result = "ok\n[image: image/jpeg, 32 base64 chars — not inlined]"
    later = result + (f"\n[screenshot image removed after consumption, tool_use_id={cid}, "
                      "image_1_media_type=image/jpeg image_1_base64_chars=32]")
    prefix = "2026-01-01 00:00:03,555 - INFO - [default] "
    reports = [at(3, event("stderr", text=f"{prefix}tool_call: {name} {json.dumps(args)}")),
               at(4, event("stderr", text=f"{prefix}tool_result [{name}]: " + result.replace("\n", " ")))]
    data = evidence(tmp_path, "webqa-agent", name, args, result, reports, "ok", version=35, later=[later])
    assert [t["outputs"] for t in data.tools] == ([result] if cid == "tool-1" else [])


@pytest.mark.parametrize("ambiguous", [False, True])
def test_webqa_live_same_name_calls_need_unique_reports(ambiguous):
    trace = TraceBuffer("run", "webqa-agent", target={"runtime": {"atif": {"source": "acp_otel"}}})
    trace.turn(1, "Fill both fields")

    def acp(second, kind, **data):
        row = event(kind, input_id="input-1", invocation_id="inv", session_id="root-session", **data)
        trace.event(at(second, row), file="steps/0001/acp-events.jsonl")

    acp(0, "prompt_started")
    name = "mcp__browser__fill"
    calls = [call("a1", '{"uid":"x"}'), call("a2", '{"uid":"x"}' if ambiguous else '{"uid":"y"}')]
    for emitted in calls:
        emitted["function"]["name"] = name
    output = response("", calls)
    output["choices"][0]["finish_reason"] = "tool_calls"
    rows = exchange("a", [], output)
    rows[0]["data"]["payload"]["tools"] = [{"type": "function", "function": {"name": name}}]
    for row in rows:
        trace.event(at(1, row))
    prefix = "2026-01-01 00:00:03,555 - INFO - [default] "
    acp(2, "stderr", text=f"{prefix}tool_call: {name} " + calls[0]["function"]["arguments"])
    acp(3, "stderr", text=f"{prefix}tool_result [{name}]: done")
    acp(4, "stderr", text=f"{prefix}tool_call: {name} " + calls[1]["function"]["arguments"])
    acp(5, "stderr", text=prefix.replace("INFO", "WARNING") + f"tool_error [{name}]: blocked")
    assert not trace.evidence().tools
    history = [{"role": "assistant", "tool_calls": calls},
               {"role": "tool", "tool_call_id": "a1", "content": "done"},
               {"role": "tool", "tool_call_id": "a2", "content": "blocked"}]
    for row in exchange("b", history, response()):
        trace.event(at(6, row))
    expected = [] if ambiguous else [("a1", "succeeded", "done"), ("a2", "error", "blocked")]
    for complete in (False, True):
        if complete:
            acp(7, "prompt_completed")
        assert [(t["tool_call_id"], t["execution_status"], t["outputs"])
                for t in trace.evidence().tools] == expected


@pytest.mark.parametrize("case", ["ok", "legacy", "gap", "truncated", "no_finish", "no_error", "wrong_id",
                                  "conflicting_id", "conflicting_name", "no_result", "late_delta", "bad_args"])
def test_interrupted_emission_never_invents_execution(tmp_path, case):
    emitted = call()
    history = [{"role": "assistant", "tool_calls": [emitted]},
               {"role": "tool", "tool_call_id": "other" if case == "wrong_id" else "tool-1", "content": "42"}]
    first = dict(emitted, index=0, function=dict(emitted["function"], arguments='{"a":19,'))
    second = {"index": 0, "function": {"arguments": '"b":23}' if case != "bad_args" else '"b":23'}}
    if case == "conflicting_id":
        first["id"], second["id"] = "other", "tool-1"
    if case == "conflicting_name":
        first["function"]["name"], second["function"]["name"] = "other", "calculate_sum"
    network = [exchange("a", [], response())[0]]
    for i, part in enumerate((first, second, None), 1):
        choice = dict(index=0, delta={"tool_calls": [part]} if part else {},
                      finish_reason="tool_calls" if not part and case != "no_finish" else None)
        network.append(event("llm_delta", call_id="a", payload={"choices": [choice]},
                             sequence=7 if case == "gap" and i == 2 else i, truncated=case == "truncated"))
    if case == "late_delta":
        network.append(event("llm_delta", call_id="a", payload={"choices": [{"index": 0, "delta": {"content": "!"}}]}, sequence=4))
    if case != "no_error":
        network.append(event("llm_error", call_id="a", error="stream reset by client (CANCEL)", error_code="reset"))
    network += exchange("b", [] if case == "no_result" else history, response())
    fixture(tmp_path, "microclaw", [], network)
    data = read_evidence(tmp_path, builder_version=23 if case == "legacy" else 24)
    graph = resolve_hierarchy(data)
    assert not data.tools
    links = [link for group in graph.tool_relations.values() for link in group]
    assert [link["status"] for link in links] == ["result_observed" if case == "ok" else "unobserved"]
    if case == "ok":
        assert data.models[0]["status"] == "error"
        assert [ref["line"] for ref in links[0]["evidence"]] == [1, 2, 3, 4, 5, 6]
