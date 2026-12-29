"""Incremental parsing must leave every live prefix equivalent to a cold read."""
import json
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

pytest.importorskip("harbor.models.trajectories")

from agentbench.observe.interactions import InteractionIndex
from agentbench.trajectory.atif import TraceBuffer, generate_trajectory, capture
from agentbench.trajectory import evidence
from agentbench.trajectory.evidence import network
from tests.test_atif_live_projection import call, event, reply


def trace():
    buf = TraceBuffer("run", "sample", require_client=True,
                      target={"runtime": {"atif": {"source": "acp_wire"}}})
    buf.turn(1, "start")
    return buf


def test_same_position_in_two_spans_keeps_its_own_digest_without_changing_json():
    buf = trace()
    row = {"context": {"run_id": "run"}, "span_id": "one"}
    buf.event(row, file="otel/spans.jsonl", line=4)
    row["span_id"] = "two"
    buf.event(row, file="otel/spans.jsonl", line=4)
    original = json.dumps(buf.rows)
    with patch.object(evidence, "stable_id", wraps=evidence.stable_id) as digest:
        first, second = evidence.references(buf.rows)
        assert first["digest"] != second["digest"]
        assert evidence.references(buf.rows) == [first, second]
        assert digest.call_count == 2
    assert json.dumps(buf.rows) == original
    assert evidence.references(json.loads(original)) == [first, second]


def test_same_call_and_position_in_another_buffer_do_not_reuse_a_reply():
    first, second = trace(), trace()
    for buf, text in [(first, "one"), (second, "two")]:
        buf.event(event("llm_request", payload={}))
        buf.event(event("client_response", client_payload=reply(text), complete=True),
                  file="logs/client_responses/a.json")
        assert generate_trajectory(buf)["steps"][-1]["message"] == text
    assert generate_trajectory(first)["steps"][-1]["message"] == "one"


def test_repeated_checkpoints_reuse_only_unchanged_events():
    buf = trace()
    payload = reply("done")
    buf.event(event("llm_request", payload={"messages": [{"role": "user", "content": "start"}]}))
    buf.event(event("llm_response", status=200, payload=payload))
    with patch.object(capture, "_reply", wraps=capture._reply) as decode, \
            patch.object(capture, "_request_data", wraps=capture._request_data) as request, \
            patch.object(network, "_parsed", wraps=network._parsed) as parse:
        pending = generate_trajectory(buf)
        assert [s["source"] for s in pending["steps"]] == ["user"]
        assert generate_trajectory(buf) == pending
        assert (request.call_count, decode.call_count, parse.call_count) == (1, 1, 2)
        buf.event(event("client_response", client_payload=payload, complete=True),
                  file="logs/client_responses/a.json")
        delivered = generate_trajectory(buf)
        assert delivered["steps"][-1]["message"] == "done"
        buf.turn(2, "next")
        buf.event(event("llm_request", "b", payload={}))
        generate_trajectory(buf)
        assert (request.call_count, decode.call_count, parse.call_count) == (2, 2, 4)
        assert len(pending["steps"]) == 1
        assert len(delivered["steps"]) == 2


def test_reused_ids_late_receipts_and_duplicate_delivery_match_cold_prefix():
    answer = reply("", call())
    events = [
        (event("llm_request", payload={"tools": []}), "logs/network.jsonl"),
        (event("llm_response", payload=answer), "logs/network.jsonl"),
        (event("client_response", client_payload=answer, complete=True), "logs/client_responses/a.json"),
        (event("llm_request", "b", payload={"messages": [{"role": "tool", "tool_call_id": "tool",
                                                            "content": "from history"}]}), "logs/network.jsonl"),
        ({"event": "session_update", "data": {"session_id": "s", "update": {
            "sessionUpdate": "tool_call_update", "toolCallId": "tool", "status": "completed",
            "rawOutput": "actual receipt"}}}, "steps/0001/acp-events.jsonl"),
        (event("client_response", client_payload=answer, complete=True), "logs/client_responses/a.json"),
        (event("llm_request", "b", payload={}), "logs/network.jsonl"),
    ]
    buf = trace()
    for n, (row, file) in enumerate(events, 1):
        buf.event(row, file=file)
        cold = trace()
        for old, name in events[:n]:
            cold.event(old, file=name)
        expected = generate_trajectory(cold)
        doc = generate_trajectory(buf)
        assert doc == expected
        if n == 5:
            assert doc["steps"][-1]["observation"]["results"][0]["content"] == "actual receipt"
        doc["steps"].clear()
        doc["extra"]["abb"].clear()
        assert generate_trajectory(buf) == expected
    assert "duplicate_response" in {x["code"] for x in expected["extra"]["abb"]["issues"]}


def test_wire_index_matches_static_for_interleaved_calls_and_late_errors():
    live, rows = network.LiveWire(), []
    for i, raw in enumerate([
        event("llm_request", "b", payload={"messages": []}),
        event("llm_request", "a", payload={"messages": []}),
        event("llm_delta", "b", sequence=1, payload={"choices": []}),
        event("llm_response", "a", payload=reply("A")),
        event("llm_response", "b", payload=reply("B")),
        event("llm_error", "a", error="late", error_code="interrupted"),
    ], 1):
        row = {"file": "logs/network.jsonl", "line": i, "raw": raw}
        rows.append(row)
        live.append(row)
        reference = InteractionIndex(Path(), (), rows=deepcopy(rows))
        assert network.network_models(live) == network.network_models(reference)
    assert network.network_models(live, lead=timedelta(0)) == network.network_models(reference, lead=timedelta(0))
