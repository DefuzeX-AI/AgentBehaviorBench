"""Input provenance when history adds fields to an independently observed call."""
from copy import deepcopy
import json

import pytest

from agentbench.trajectory.atif import TraceBuffer, generate_trajectory
from agentbench.trajectory.atif.reader import read_evidence
from agentbench.trajectory.evidence.network import history_matches
from tests.test_atif_live_projection import event, reply


def sample(change=None):
    p = TraceBuffer("run", "agent")
    p.turn(1, "start")
    args = {"fruit": "pear", "options": {"count": 1}}
    emitted = {"id": "t", "function": {"name": "count", "arguments": json.dumps(args)}}
    p.event(event("llm_request", payload={}))
    p.event(event("llm_response", payload=reply("", emitted)))
    updates = [
        {"sessionUpdate": "tool_call", "toolCallId": "t", "status": "pending", "rawInput": deepcopy(args)},
        {"sessionUpdate": "tool_call_update", "toolCallId": "t", "status": "completed", "rawOutput": "the receipt"},
    ]
    history = deepcopy(emitted)
    extended = {**deepcopy(args), "z": 0, "a": 2}
    messages = [{"role": "assistant", "tool_calls": [history]},
                {"role": "tool", "tool_call_id": "t", "content": "different representation"}]
    if change == "missing":
        updates.clear()
    elif change == "pending":
        updates.pop()
    elif change == "no_raw":
        del updates[0]["rawInput"]
    elif change == "wrong_card_name":
        updates[0]["name"] = "another"
    elif change == "wrong_raw":
        updates[0]["rawInput"]["options"]["count"] = True
    elif change == "conflicting_raw":
        updates[-1]["rawInput"] = {"fruit": "apple"}
    elif change == "duplicate_receipt":
        updates.append(deepcopy(updates[-1]))
    elif change == "extra_card":
        updates.insert(0, deepcopy(updates[0]))
    elif change == "unrelated":
        for u in updates:
            u["toolCallId"] = "other"
    elif change == "different":
        extended["fruit"] = "apple"
    elif change == "deleted":
        del extended["fruit"]
    elif change == "type":
        extended["options"]["count"] = True
    elif change == "nested":
        extended["options"]["extra"] = 0
    elif change == "fake_name":
        history["function"]["name"] = "another"
    elif change == "different_id":
        history["id"] = "other"
    elif change == "forged_result":
        messages[-1]["name"] = "another"
    elif change == "duplicate_message":
        messages.append(deepcopy(messages[-1]))
    elif change == "duplicate_history":
        messages[0]["tool_calls"].append(deepcopy(history))
    elif change == "out_of_order":
        messages.reverse()
    history["function"]["arguments"] = json.dumps(extended)
    if change == "duplicate_key":
        history["function"]["arguments"] = '{"fruit":"plum","fruit":"pear","options":{"count":1},"z":0}'
    for i, row in enumerate(updates, 1):
        p.event(event("session_update", session_id="s", update=row), file="steps/0001/acp-events.jsonl", line=i)
    p.event(event("llm_request", "b", payload={"messages": messages}))
    p.event(event("llm_response", "b", payload=reply("finished")))
    return p, messages, {"id": "t", "name": "count", "arguments": args}


def projection(bundle):
    doc = generate_trajectory(bundle)
    assert doc["schema_version"] == "ATIF-v1.8"
    origin = next(s for s in doc["steps"] if s.get("tool_calls"))
    reader = next(s for s in doc["steps"] if s.get("message") == "finished")
    call, = origin["tool_calls"]
    entry, = reader["extra"]["abb"]["model_input_delta"]
    return origin, call, entry, call.get("extra", {}).get("abb", {}).get("model_result_refs")


def test_added_history_fields_link_the_input_without_changing_the_execution():
    p, messages, emitted = sample()
    assert not history_matches(messages, 1, emitted, strict=True)
    assert not history_matches(messages, 1, emitted)
    origin, call, entry, refs = projection(p)
    assert entry["history_added_argument_keys"] == ["a", "z"]
    assert entry["source_step_id"] == origin["step_id"] == 2
    assert refs == [{"step_id": 3, "message_index": 1}]
    assert call["arguments"] == emitted["arguments"]
    assert entry["content"] == "different representation"
    assert origin["observation"]["results"][0]["content"] == "the receipt"


@pytest.mark.parametrize("change", [
    "missing", "pending", "no_raw", "wrong_raw", "conflicting_raw", "duplicate_receipt", "extra_card",
    "unrelated", "different", "deleted", "type", "nested", "fake_name", "different_id", "forged_result",
    "duplicate_history", "duplicate_key", "duplicate_message", "out_of_order", "scope", "ambiguous", "legacy",
    "wrong_card_name", "truncated",
])
def test_unverified_history_stays_visible_without_a_link(change):
    p, _, _ = sample(change)
    bundle = read_evidence(p, builder_version=31 if change == "legacy" else 32)
    if change == "scope":
        bundle.models[0]["invocation_id"] = "original"
        bundle.models[1]["invocation_id"] = "another"
    if change == "ambiguous":
        bundle.models[0]["ambiguous_tool_ids"] = ["t"]
    if change == "truncated":
        bundle.models[1]["raw_request"] = {"truncated": True}
    _, _, entry, refs = projection(bundle)
    assert entry["content"] == "different representation"
    assert not refs and "source_step_id" not in entry and "history_added_argument_keys" not in entry
