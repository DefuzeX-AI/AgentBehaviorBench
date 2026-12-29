"""ATIF v14 classifies recorded evidence without inventing an execution."""
import json
from pathlib import Path

import pytest

from agentbench.trajectory.atif.bundle import export_bundle
from agentbench.trajectory.atif.bundle_validation import verify_bundle
from agentbench.trajectory.atif.export import build_export
from agentbench.trajectory.atif.hierarchy import resolve_hierarchy
from agentbench.trajectory.atif.reader import read_evidence
from agentbench.trajectory.atif.slim import iter_pointers, stored_document
from agentbench.trajectory.evidence.network import terminal_failure
from tests.atif_fixtures import lines, save
from tests.test_atif_acp_wire import setup_run


def configure(root, **options):
    path = root / "request/target.json"
    target = json.loads(path.read_text())
    target["runtime"]["atif"].update(options)
    save(path, target)


def without_receipt(root):
    rows = setup_run(root)
    path = root / "steps/0001/acp-events.jsonl"
    events = [json.loads(line) for line in path.read_text().splitlines()]
    lines(path, events[:1] + events[3:])
    return rows


def project(root):
    export, _ = build_export(root)
    doc = stored_document(export.document, root)
    step = next(step for step in doc["steps"] if step.get("tool_calls"))
    return export.validation, step


def test_history_is_evidence_of_delivery_only(tmp_path):
    without_receipt(tmp_path)
    report, step = project(tmp_path)
    assert report["status"] == "partial"
    assert [issue["code"] for issue in report["issues"]] == ["tool_execution_unconfirmed"]
    assert "observation" not in step and report["observed_tools"] == 0
    annotation = step["tool_calls"][0]["extra"]["abb"]
    assert annotation["kind"] == "result_observed"
    assert annotation["message_index"] == 2
    assert [r["line"] for r in iter_pointers(annotation["evidence"])] == [1, 2, 3]
    old = resolve_hierarchy(read_evidence(tmp_path, builder_version=13))
    assert [issue.code for issue in old.issues] == ["tool_unobserved"]


@pytest.mark.parametrize("change", ["args", "conflict", "truncated", "repeat", "order"])
def test_mismatched_or_nonunique_history_stays_unobserved(tmp_path, change):
    rows = without_receipt(tmp_path)
    history = rows[2]["data"]["payload"]["messages"]
    if change == "args":
        history[1]["tool_calls"][0]["function"]["arguments"] = '{"other":1}'
    if change == "conflict":
        history.append({**history[-1], "content": "other"})
    if change == "truncated":
        rows[2]["data"]["truncated"] = True
    if change == "repeat":
        history.insert(1, history[1])
    if change == "order":
        history.reverse()
    lines(tmp_path / "network.jsonl", rows)
    report, step = project(tmp_path)
    assert report["tool_evidence"] == {"unobserved": 1}
    assert "observation" not in step


def structured_run(root):
    rows = without_receipt(root)
    rows[2]["data"]["payload"]["messages"] = [{"role": "user", "content": "next"}]
    rows[0]["data"]["payload"]["tools"][0]["function"]["parameters"] = {
        "type": "object", "properties": {"answer": {"type": "integer"}}}
    lines(root / "network.jsonl", rows)
    return rows


def test_only_declared_schema_with_valid_arguments_changes_classification(tmp_path):
    root = tmp_path / "run"
    rows = structured_run(root)
    assert project(root)[0]["status"] == "partial"
    configure(root, structured_outputs=["calculate_sum"])
    report, step = project(root)
    assert report["status"] == "complete" and "observation" not in step
    call, = step["tool_calls"]
    assert call["arguments"] == {} and call["extra"]["abb"]["kind"] == "structured_output"
    assert report["tool_evidence"] == {"structured_output": 1}
    assert resolve_hierarchy(read_evidence(root, builder_version=13)).issues
    path = Path(export_bundle(root, tmp_path / "out")["path"])
    assert verify_bundle(path)["passed"]
    rows[0]["data"]["payload"]["tools"][0]["function"]["parameters"]["required"] = ["answer"]
    lines(root / "network.jsonl", rows)
    assert project(root)[0]["tool_evidence"] == {"unobserved": 1}


def test_execution_takes_precedence_over_a_schema_declaration(tmp_path):
    setup_run(tmp_path)
    configure(tmp_path, structured_outputs=["calculate_sum"])
    report, step = project(tmp_path)
    assert report["tool_evidence"] == {"exact": 1}
    assert step["observation"]["results"][0]["content"] == "42"


@pytest.mark.parametrize("protocol,history,linked", [(False, "call_t", False), (True, "wrong", False),
                                                       (True, "call_t", True)])
def test_llxprt_matches_both_id_prefixes(tmp_path, protocol, history, linked):
    rows = setup_run(tmp_path)
    path = tmp_path / "steps/0001/acp-events.jsonl"
    events = [json.loads(line) for line in path.read_text().splitlines()]
    for event in events[1:3]:
        event["data"]["update"]["toolCallId"] = "hist_tool_t"
    lines(path, events)
    messages = rows[2]["data"]["payload"]["messages"]
    messages[1]["tool_calls"][0]["id"] = messages[2]["tool_call_id"] = history
    lines(tmp_path / "network.jsonl", rows)
    if protocol:
        configure(tmp_path, tool_id_protocol="llxprt")
    report, step = project(tmp_path)
    assert ("observation" in step) == linked
    if linked:
        result, = step["observation"]["results"]
        assert result["source_call_id"] == "t"
        assert result["extra"]["abb"]["acp_tool_call_id"] == "hist_tool_t"
        assert report["status"] == "complete"
        assert resolve_hierarchy(read_evidence(tmp_path, builder_version=13)).issues


def test_recorded_failure_does_not_hide_a_missing_reply(tmp_path):
    rows = setup_run(tmp_path)
    rows[-1]["event"] = "llm_error"
    rows[-1]["data"] = {"call_id": "final", "error_code": "transport_error", "error": "Client disconnected."}
    lines(tmp_path / "network.jsonl", rows)
    export, _ = build_export(tmp_path)
    report = export.validation
    assert report["status"] == "partial"
    assert report["coverage"]["recorded_model_failures"] == {"failed": 1}
    assert "unconfirmed_acp_reply" in [i["code"] for i in report["issues"]]
    assert "unfinished_or_failed_model" in [i.code for i in read_evidence(tmp_path, builder_version=13).issues]
    doc = stored_document(export.document, tmp_path)
    assert any(s.get("extra", {}).get("abb", {}).get("terminal_failure") for s in doc["steps"])


def test_terminal_error_needs_a_complete_recorded_exchange():
    def row(kind, number, **data):
        return {"file": "network.jsonl", "line": number,
                "raw": {"event": "llm_" + kind, "data": {"call_id": "m", **data}}}
    request = row("request", 1, payload={"messages": ["prompt"]})
    error = row("error", 3, error_code="transport_error", error="stream reset by client (CANCEL)")
    frame = row("delta", 2, sequence=1, payload={"choices": []})
    assert terminal_failure([request, frame, error])["status"] == "cancelled"
    assert terminal_failure([request, frame]) is None
    assert terminal_failure([request, row("chunk", 2, sequence=1), error]) is None
    for bad in ({"sequence": 2}, {"call_id": "other"}, {"truncated": True}):
        assert terminal_failure([request, row("delta", 2, **{"sequence": 1, "payload": {}, **bad}), error]) is None
