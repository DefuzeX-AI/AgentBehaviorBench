"""Opt-in ACP coverage, without synthetic Agent inference spans."""
import json

import pytest

from agentbench.trajectory.atif.export import build_export
from agentbench.trajectory.atif.slim import stored_document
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
    assert [r["line"] for r in background["evidence"]] == [3, 4]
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
