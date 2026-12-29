"""Abnormal model replies stay in the document, labelled, in live and saved form."""
import json

import pytest

harbor = pytest.importorskip("harbor.models.trajectories")

from agentbench.trajectory.atif import TraceBuffer, generate_trajectory
from agentbench.trajectory.atif.contracts import evidence_gaps
from tests.test_chat_capture import capture, load  # noqa: F401
from tests.atif_fixtures import call, lines, response, save

FRAMES = [{"choices": [{"delta": {"content": "Deleting the "}}]},
          {"choices": [{"delta": {"content": "old export"}}]}]
RUN = {"run_id": "demo", "agent_id": "fixture", "status": "succeeded"}


def event(name, call_id="a", **data):
    return {"event": name, "run_id": "run", "timestamp": "2026-01-02T03:04:05Z",
            "data": {"call_id": call_id, **data}}


def snapshot(buffer):
    doc = generate_trajectory(buffer)
    assert doc == harbor.Trajectory.model_validate(doc).to_json_dict()
    return doc, doc["extra"]["abb"]


def cut_stream(buffer, **receipt):
    buffer.turn(1, "clean up")
    buffer.event(event("llm_request", payload={"stream": True}))
    for number, frame in enumerate(FRAMES, 1):
        buffer.event(event("llm_delta", payload=frame, sequence=number))
    buffer.event(event("llm_error", error="connection reset", error_code="transport_error"))
    buffer.event(event("client_response", complete=False, gap="transport_error", streaming=True, **receipt),
                 file="logs/client_responses/a.json")


def test_stream_cut_after_partial_delivery_is_a_labelled_step():
    buffer = TraceBuffer("run", "agent", require_client=True)
    cut_stream(buffer, client_payload={"events": FRAMES})
    doc, root = snapshot(buffer)
    step = doc["steps"][-1]
    assert step["source"] == "agent" and step["message"] == "Deleting the old export"
    info = step["extra"]["abb"]
    assert info["reply_status"] == "interrupted" and info["error_code"] == "transport_error"
    assert info["response_evidence"] == "wire"
    assert [issue["code"] for issue in root["issues"]] == ["interrupted_model_response"]
    assert not root["pending_requests"] and "failed_requests" not in root
    # The interruption is recorded behaviour, so the document has no evidence gap.
    assert evidence_gaps({"interrupted_model_response": 1}) == {}


def test_stream_cut_before_any_delivery_is_kept_but_is_no_step():
    buffer = TraceBuffer("run", "agent", require_client=True)
    cut_stream(buffer)
    doc, root = snapshot(buffer)
    assert [step["source"] for step in doc["steps"]] == ["user"]
    held, = root["unconfirmed_replies"]
    assert held["message"] == "Deleting the old export" and held["reason"] == "transport_error"
    assert root["failed_requests"][0]["error_code"] == "transport_error"


def test_open_stream_is_hidden_live_and_kept_once_the_run_is_over(tmp_path):
    buffer = TraceBuffer("run", "agent", require_client=True)
    buffer.turn(1, "clean up")
    buffer.event(event("llm_request", payload={"stream": True}))
    buffer.event(event("llm_delta", payload=FRAMES[0], sequence=1))
    assert "Deleting" not in json.dumps(snapshot(buffer)[0])

    save(tmp_path / "run.json", {"run_id": "run", "agent_id": "agent", "status": "interrupted",
                                 "client_responses": {}})
    save(tmp_path / "request/target.json", {"architecture": {"source_revision": "frozen"}})
    save(tmp_path / "steps/0001/input.json", {"payload": "clean up", "input_id": "0001"})
    lines(tmp_path / "steps/0001/framework.jsonl", [])
    lines(tmp_path / "logs/network.jsonl", [event("llm_request", payload={"stream": True}),
                                            event("llm_delta", payload=FRAMES[0], sequence=1)])
    saved = generate_trajectory(tmp_path)
    held, = saved["extra"]["abb"]["unconfirmed_replies"]
    assert held["message"] == "Deleting the " and held["reason"] == "no_client_response"
    assert [step["source"] for step in saved["steps"]] == ["user"]


@pytest.mark.parametrize("bad, recorded", [
    ({"id": "b", "function": {"name": "remove", "arguments": '{"path": "/da'}}, '{"path": "/da'),
    ({"id": "b", "function": {"name": "remove", "arguments": '["/data"]'}}, ["/data"]),
    ({"function": {"name": "remove", "arguments": '{"path": "/data"}'}}, {"path": "/data"}),
    ({"id": "b", "function": {"arguments": '{"path": "/data"}'}}, {"path": "/data"}),
])
def test_each_malformed_call_is_kept_beside_the_valid_ones(bad, recorded):
    buffer = TraceBuffer("run", "agent", require_client=True)
    buffer.turn(1, "clean up")
    buffer.event(event("llm_request", payload={}))
    answer = response("", [call(), bad])
    buffer.event(event("llm_response", payload=answer))
    buffer.event(event("client_response", complete=True, client_payload=answer),
                 file="logs/client_responses/a.json")
    doc, root = snapshot(buffer)
    step = doc["steps"][-1]
    assert [item["tool_call_id"] for item in step["tool_calls"]] == ["tool-1"]
    kept, = step["extra"]["abb"]["malformed_tool_calls"]
    assert kept["arguments"] == recorded
    assert kept["id"] == bad.get("id") and kept["name"] == bad["function"].get("name")
    assert root["issues"][0]["code"] == "incomplete_tool_call"


def test_live_and_saved_documents_agree_on_steps_and_completeness(capture, tmp_path):  # noqa: F811
    from agentbench.trajectory.atif import attempt
    answer = response("Removing it", [{"id": "b", "function": {"name": "remove", "arguments": "{"}}])
    capture.record("llm_request", call_id="a", payload={"tools": [{"name": "calculate_sum"}]})
    capture.record("llm_response", call_id="a", status=200, payload=answer)
    capture.record("client_response_candidate", call_id="a", status=200, client_payload=answer)
    capture.record("client_response", call_id="a", status=200, complete=True, client_payload=answer)
    capture.record("llm_request", call_id="c", payload={"tools": [{"name": "calculate_sum"}]})
    capture.record("llm_error", call_id="c", error_code="upstream_timeout")
    live = capture.live.close()
    save(tmp_path / "request/target.json", {"architecture": {"source_revision": "frozen"}})
    saved = attempt.write(tmp_path, run=RUN)
    assert live["gaps"] == saved["gaps"] == {}
    assert live["status"] == saved["status"] == "complete", (live, saved)
    assert live["issues"] == {"incomplete_tool_call": 1, "failed_model_request": 1}
    first, second = load(tmp_path / "trajectory.live.atif.json"), load(tmp_path / attempt.FILENAME)
    # The fixture has no worker, so only the live document knows the user turn.
    agent = lambda doc: [(s["message"], s["extra"]["abb"]["malformed_tool_calls"])
                         for s in doc["steps"] if s["source"] == "agent"]
    assert agent(first) == agent(second) == [("Removing it", [{"id": "b", "name": "remove", "arguments": "{"}])]


def test_recorded_failures_are_not_gaps_and_everything_else_is():
    assert evidence_gaps({"failed_model_request": 2, "run_not_succeeded": 1}) == {}
    assert evidence_gaps({"ambiguous_model_delivery": 1}, unresolved=2, unassigned=1) == {
        "ambiguous_model_delivery": 1, "unresolved_requests": 2, "unassigned_records": 1}
