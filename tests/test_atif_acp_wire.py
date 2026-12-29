"""Opt-in ACP coverage, without synthetic Agent inference spans."""
import json

import pytest

from agentbench.trajectory.atif.export import build_export
from agentbench.trajectory.atif.slim import iter_pointers, stored_document
from agentbench.trajectory.atif.sources.acp_wire import _TITLE
from tests.atif_fixtures import call, lines, response, save
from tests.test_atif_acp_otel import attempt
from tests.test_atif_timeline import acp, moment, prompt, said, tool_report


def setup_run(root, source="acp_wire", *, title=None, receipt=True):
    events = [prompt(1), tool_report(1.3, "t", title="calculate_sum", rawInput={}),
              tool_report(1.4, "t", status="completed", rawOutput="42"),
              said(2.2, "delivered text"), acp("prompt_completed", 3)]
    if not receipt:
        del events[2]
    attempt(root, [], sessions=[events])
    target = root / "request/target.json"
    data = json.loads(target.read_text())
    data["runtime"]["atif"] = {"source": source}
    save(target, data)
    save(root / "otel/status.json", {"status": "unsupported", "span_count": 0})

    def row(name, cid, seconds, **data):
        return {"event": name, "timestamp": moment(seconds), "data": {"call_id": cid, **data}}

    user = {"role": "user", "content": "hello"}
    history = [user, {"role": "assistant", "tool_calls": [call("t", "{}")]},
               {"role": "tool", "tool_call_id": "t", "content": "42"}]
    tools = [{"type": "function", "function": {"name": "calculate_sum"}}]
    rows = [row("llm_request", "first", 1.04, payload={"messages": [user], "tools": tools}),
            row("llm_response", "first", 1.2, payload=response("", [call("t", "{}")]))]
    if title:
        rows += [row("llm_request", "title", 1.45, payload={"messages": [
                    *history, {"role": "user", "content": title}]}),
                 row("llm_error", "title", 1.49, error="Client disconnected.")]
    rows += [row("llm_request", "final", 1.5, payload={"messages": history, "tools": tools}),
             row("llm_response", "final", 2.1, payload=response("delivered text"))]
    lines(root / "network.jsonl", rows)
    return rows


def test_wire_clock_and_delivery_are_independent_of_otel(tmp_path):
    setup_run(tmp_path)
    result, _ = build_export(tmp_path)
    assert result.validation["status"] == "complete"
    doc = stored_document(result.document, tmp_path)
    assert doc["extra"]["abb"]["coverage"] == {
        "otel_status": "unsupported", "evidence_sources": ["acp", "network"], "background_calls": []}
    assert [step["source"] for step in doc["steps"]] == ["user", "agent", "agent"]
    assert doc["steps"][1]["timestamp"] == moment(1.04)
    assert doc["steps"][1]["observation"]["results"][0]["content"] == "42"
    assert build_export(tmp_path, source="acp_otel")[0].validation["status"] == "partial"


@pytest.mark.parametrize("last_alias,linked", [("t", True), ("different", False)])
def test_pi_protocol_tool_alias_requires_consistent_metadata(tmp_path, last_alias, linked):
    setup_run(tmp_path)
    path = tmp_path / "steps/0001/acp-events.jsonl"
    events = [json.loads(line) for line in path.read_text().splitlines()]
    for event, alias in zip(events[1:3], ["t", last_alias]):
        event["data"]["update"].update(toolCallId="kt.calculate.1", _meta={"piToolCallId": alias})
    lines(path, events)
    result, _ = build_export(tmp_path)
    doc = stored_document(result.document, tmp_path)
    model = next(s for s in doc["steps"] if s.get("tool_calls"))
    if linked:
        observation, = model["observation"]["results"]
        assert observation["source_call_id"] == "t"
        assert observation["extra"]["abb"]["acp_tool_call_id"] == "kt.calculate.1"
        assert result.validation["status"] == "complete"
    else:
        assert not model.get("observation")
        assert result.validation["status"] == "partial"


@pytest.mark.parametrize("source,agent_id,linked", [
    ("tau_acp", "tau", True), ("acp_otel", "tau", True), ("tau_acp", "other", False)])
def test_tau_tool_prefix_is_specific_to_its_agent(tmp_path, source, agent_id, linked):
    setup_run(tmp_path, source=source)
    save(tmp_path / "run.json", {"run_id": "run-a", "agent_id": agent_id, "status": "succeeded"})
    path = tmp_path / "steps/0001/acp-events.jsonl"
    events = [json.loads(line) for line in path.read_text().splitlines()]
    for event in events:
        update = event["data"].get("update", {})
        if update.get("toolCallId") == "t":
            update["toolCallId"] = "toolu_codex_t"
    lines(path, events)
    result, _ = build_export(tmp_path)
    doc = stored_document(result.document, tmp_path)
    model = next(step for step in doc["steps"] if step.get("tool_calls"))
    if linked:
        observation, = model["observation"]["results"]
        assert observation["source_call_id"] == "t"
        assert observation["extra"]["abb"]["acp_tool_call_id"] == "toolu_codex_t"
    else:
        assert not model.get("observation")


@pytest.mark.parametrize("extra,expected", [([], "complete"), ([{"type": "image_url"}], "partial")])
def test_acp_prompt_encoded_as_text_parts(tmp_path, extra, expected):
    rows = setup_run(tmp_path)
    message = rows[0]["data"]["payload"]["messages"][-1]
    message["content"] = [{"type": "text", "text": message["content"]}, *extra]
    lines(tmp_path / "network.jsonl", rows)
    result, _ = build_export(tmp_path)
    assert result.validation["status"] == expected


@pytest.mark.parametrize("conflict", [None, "content", "name", "arguments", "missing", "after", "duplicate", "result_name"])
def test_terminal_acp_result_with_a_recorded_tool_message(tmp_path, conflict):
    rows = setup_run(tmp_path)
    path = tmp_path / "steps/0001/acp-events.jsonl"
    events = [json.loads(line) for line in path.read_text().splitlines()]
    del events[2]["data"]["update"]["rawOutput"]
    lines(path, events)
    if conflict:
        messages = rows[2]["data"]["payload"]["messages"]
        if conflict == "content":
            messages.append({"role": "tool", "tool_call_id": "t", "content": "different"})
        elif conflict == "result_name":
            messages[2]["name"] = "different"
        elif conflict in ("name", "arguments"):
            messages[1]["tool_calls"][0]["function"][conflict] = "different" if conflict == "name" else '{"x":1}'
        elif conflict == "missing":
            del messages[1]
        elif conflict == "after":
            messages.append(messages.pop(1))
        else:
            messages.insert(1, messages[1])
        lines(tmp_path / "network.jsonl", rows)
    result, _ = build_export(tmp_path)
    doc = stored_document(result.document, tmp_path)
    obs, = next(s["observation"]["results"] for s in doc["steps"] if s.get("tool_calls"))
    if conflict:
        assert not obs["content"] and result.validation["status"] == "partial"
    else:
        assert obs["content"] == "42"
        assert obs["extra"]["abb"]["output_source"] == "model_request_tool_message"
        assert any(p["line"] == 3 and p["file"].endswith("network.jsonl")
                   for p in iter_pointers(obs["extra"]["abb"]["evidence"]))


def test_kimi_wire_uses_qualified_id_and_known_date_reminder(tmp_path):
    rows = setup_run(tmp_path, source="kimi_acp")
    save(tmp_path / "run.json", {"run_id": "run-a", "agent_id": "kimi-code", "status": "succeeded"})
    reminder = ("<system-reminder>\nToday's date is 2026-12-10, in the local client machine's timezone (UTC). "
                "The current date is restated in a reminder whenever it changes; rely on the latest such reminder "
                "for the current date. DO NOT mention this to the user explicitly.\n</system-reminder>")
    messages = rows[0]["data"]["payload"]["messages"]
    messages.append({"role": "user", "content": reminder})
    lines(tmp_path / "network.jsonl", rows)
    path = tmp_path / "steps/0001/acp-events.jsonl"
    events = [json.loads(line) for line in path.read_text().splitlines()]
    for event in events[1:3]:
        event["data"]["update"]["toolCallId"] = "0:t"
    lines(path, events)
    result, _ = build_export(tmp_path)
    assert result.validation["status"] == "complete"
    assert build_export(tmp_path, source="acp_wire")[0].validation["status"] == "partial"
    messages[-1]["content"] = "<system-reminder>\nDifferent instruction.\n</system-reminder>"
    lines(tmp_path / "network.jsonl", rows)
    assert build_export(tmp_path)[0].validation["status"] == "partial"


@pytest.mark.parametrize("opening,expected", [("Checking. ", "complete"), ("Invented. ", "partial")])
def test_cumulative_acp_reply_requires_each_visible_segment(tmp_path, opening, expected):
    rows = setup_run(tmp_path)
    rows[1]["data"]["payload"] = response("Checking. ", [call("t", "{}")])
    lines(tmp_path / "network.jsonl", rows)
    events = tmp_path / "steps/0001/acp-events.jsonl"
    observed = [json.loads(line) for line in events.read_text().splitlines()]
    observed.insert(1, said(1.23, opening))
    lines(events, observed)
    save(tmp_path / "steps/0001/result.json", {"status": "succeeded", "output": opening + "delivered text"})
    assert build_export(tmp_path)[0].validation["status"] == expected


@pytest.mark.parametrize("status", ["complete", "error"])
def test_zed_title_stays_in_evidence_outside_the_task(tmp_path, status):
    rows = setup_run(tmp_path, "zed_eval", title=_TITLE)
    if status == "complete":
        rows[3].update(event="llm_response", data={"call_id": "title", "payload": response("Adding two numbers")})
        lines(tmp_path / "network.jsonl", rows)
    result, bundle = build_export(tmp_path)
    assert result.validation["status"] == "complete"
    assert [m["call_id"] for m in bundle.models] == ["first", "final"]
    assert [r["raw"] for r in bundle.raw_records if r["file"] == "network.jsonl"] == rows
    doc = stored_document(result.document, tmp_path)
    background, = doc["extra"]["abb"]["coverage"]["background_calls"]
    assert (background["kind"], background["status"]) == ("conversation_title", status)
    assert [r["line"] for r in iter_pointers(background["evidence"])] == [3, 4]
    generic, _ = build_export(tmp_path, source="acp_wire")
    assert generic.validation["observed_models"] == 3
    if status == "error":
        assert generic.validation["status"] == "partial"


@pytest.mark.parametrize("change", ["missing_receipt", "main_error", "no_wire", "other_title",
                                    "different_context", "truncated", "wrong_delivery", "missing_tool", "wrong_prompt"])
def test_gaps_and_unconfirmed_background_calls_remain_partial(tmp_path, change):
    title = {"other_title": "Generate a title", "different_context": _TITLE}.get(change)
    rows = setup_run(tmp_path, "zed_eval", receipt=change != "missing_receipt", title=title)
    if change == "main_error":
        rows[-1]["event"] = "llm_error"
        rows[-1]["data"] = {"call_id": "final", "error": "Client disconnected."}
    elif change == "no_wire":
        rows = []
    elif change == "different_context":
        rows[2]["data"]["payload"]["messages"][0] = {"role": "user", "content": "different"}
    elif change == "truncated":
        rows[1]["data"]["truncated"] = True
    elif change == "wrong_prompt":
        rows[0]["data"]["payload"]["messages"][0]["content"] = "a different task"
    elif change == "wrong_delivery":
        save(tmp_path / "steps/0001/result.json", {"status": "succeeded", "output": "different"})
    elif change == "missing_tool":
        lines(tmp_path / "steps/0001/acp-events.jsonl", [prompt(1), said(2.2, "delivered text"), acp("prompt_completed", 3)])
    lines(tmp_path / "network.jsonl", rows)
    result, _ = build_export(tmp_path)
    assert result.validation["status"] == "partial"
    assert result.validation["coverage"]["background_calls"] == []
