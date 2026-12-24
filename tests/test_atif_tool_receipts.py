"""Offline, cross-source evidence for calls without ordinary ACP tool cards."""
import json

import pytest

from agentbench.trajectory.atif.hierarchy import resolve_hierarchy
from agentbench.trajectory.atif.reader import read_evidence
from tests.atif_fixtures import call, event, lines, response
from tests.test_atif_native_acp import exchange, fixture


def at(second, row):
    return dict(row, timestamp=f"2026-01-01T00:00:{second:02d}+00:00")


def evidence(tmp_path, agent, name, args, result, reports, case, effective=None):
    emitted = call(args=json.dumps(args))
    emitted["function"]["name"] = name
    output = response("", [emitted])
    output["choices"][0]["finish_reason"] = "tool_calls"
    replay = dict(emitted, function={"name": name, "arguments": json.dumps(effective or args)})
    history = [{"role": "assistant", "tool_calls": [replay]},
               {"role": "tool", "tool_call_id": "tool-1", "content": result}]
    network = [at(1, r) for r in exchange("a", [], output)]
    if case == "history":
        history[1]["tool_call_id"] = "wrong"
    if case == "duplicate":
        reports += reports
    if case == "prior":
        network += [at(2, r) for r in exchange("prior", [], response())]
    network += [at(5, r) for r in exchange("b", history, response())]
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
    return read_evidence(tmp_path, builder_version=23 if case == "legacy" else 24)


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


@pytest.mark.parametrize("case", ["ok", "duplicate", "history", "scope", "quality", "type", "snippet", "prose", "error"])
def test_webqa_preserves_original_screenshot_arguments(tmp_path, case):
    name, args = "mcp__browser__take_screenshot", {"pageId": 1}
    effective = dict(args, format="jpeg", quality=56 if case == "quality" else 55)
    if case == "type":
        effective["pageId"] = True
    prefix = "2026-01-01 00:00:03,555 - \x1b[1;32m    INFO\x1b[0m - [default] " if case != "prose" else ""
    marker = "tool_error" if case == "error" else "tool_result"
    reports = [at(3, event("stderr", text=f"{prefix}tool_call: {name} {json.dumps(args)}\n")),
               at(4, event("stderr", text=f"{prefix}{marker} [{name}]: screenshot saved\n"))]
    result = "screenshot\nsaved" if case != "snippet" else "other"
    data = evidence(tmp_path, "webqa-agent", name, args, result, reports, case, effective)
    assert len(data.tools) == int(case == "ok")
    if data.tools:
        assert data.tools[0]["input_arguments"] == args and data.tools[0]["executed_arguments"] == effective
        assert data.models[0]["output"]["tool_calls"][0]["arguments"] == args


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
