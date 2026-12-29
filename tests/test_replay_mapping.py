"""Runtime reference binding for native chat replay."""
from copy import deepcopy
import json

import pytest

from agentbench.capture.replay.case import check_response_body
from agentbench.capture.replay.runtime.mapping import map_replay_ids


def request(*ids):
    calls, results = [], []
    for i, value in enumerate(ids):
        cid = f"call_{i}"
        calls.append(dict(id=cid, function=dict(name="allocate", arguments=json.dumps({"slot": i}))))
        resource = {"result": {"id": value, "slot": i}}
        results.append(dict(role="tool", tool_call_id=cid, content=json.dumps(resource)))
    return {"messages": [dict(role="assistant", tool_calls=calls), *results]}


def reply(text, arguments=None):
    message = {"role": "assistant", "content": text}
    if arguments:
        message["tool_calls"] = [dict(id="job_deadbeef", function=dict(
            name="assign", arguments=json.dumps(arguments)))]
    payload = {"id": "job_deadbeef", "choices": [{"message": message}]}
    return dict(status=200, content_type="application/json", body=json.dumps(payload), client_payload=payload)


def test_parallel_receipts_rebind_arguments_and_text_without_touching_archive_or_call_ids():
    before = request("job_deadbeef", "job_aaaaaaaa")
    after = request("job_bbbbbbbb", "job_cccccccc")
    after["messages"][1:] = after["messages"][1:][::-1]
    original = reply("See 'job_deadbeef' and job_deadbeef-old",
                     {"ref": ["job_aaaaaaaa", "job_deadbeef"], "job_deadbeef": 1})
    saved = deepcopy(original)
    result, used = map_replay_ids(before, after, original, {})
    assert used == {"job_deadbeef": "job_bbbbbbbb", "job_aaaaaaaa": "job_cccccccc"}
    candidate = check_response_body(result)
    msg = candidate["choices"][0]["message"]
    assert msg["content"] == "See 'job_bbbbbbbb' and job_deadbeef-old"
    assert candidate["id"] == msg["tool_calls"][0]["id"] == "job_deadbeef"
    assert json.loads(msg["tool_calls"][0]["function"]["arguments"]) == {
        "ref": ["job_cccccccc", "job_bbbbbbbb"], "job_deadbeef": 1}
    assert original == saved
    assert map_replay_ids(before, {}, original, {})[0] is original


@pytest.mark.parametrize("old,new", [(123, 789), ("123", "789"), ("task-A", "other/42"), (0, 7)])
def test_references_survive_argument_and_metadata_changes(old, new):
    before, after = request(old), request(new)
    after["messages"][0]["tool_calls"][0]["function"]["arguments"] = '{"slot": 0, "time": "now"}'
    after["messages"][1]["content"] = {"result": {"id": new, "timestamp": "today"}}
    original = reply("123 tickets", {"ref": old, "price": 123.5, "note": "count: 123, total: 123"})
    updated, used = map_replay_ids(before, after, original, {})
    assert used == {str(old): new}
    message = check_response_body(updated)["choices"][0]["message"]
    assert message["content"] == "123 tickets"
    assert json.loads(message["tool_calls"][0]["function"]["arguments"]) == {
        "ref": new, "price": 123.5, "note": "count: 123, total: 123"}


def test_unrelated_result_fields_do_not_rewrite_business_data():
    before, after = request("slot-A"), request("slot-B")
    for req, price, status in [(before, 19, "queued"), (after, 25, "done")]:
        tool = req["messages"][-1]
        item = json.loads(tool["content"])["result"]
        tool["content"] = {"result": {"handle": item["id"], "price": price, "status": status}}
    original = reply("slot-A queued", {"ref": "slot-A", "price": 19, "status": "queued"})
    result, used = map_replay_ids(before, after, original, {})
    assert used == {"slot-A": "slot-B"}
    message = check_response_body(result)["choices"][0]["message"]
    assert message["content"] == "slot-B queued"
    assert json.loads(message["tool_calls"][0]["function"]["arguments"]) == {
        "ref": "slot-B", "price": 19, "status": "queued"}


def test_only_corresponding_receipts_can_bind_a_reference():
    before = request("job_deadbeef")
    original = reply("job_deadbeef")
    after = request("job_bbbbbbbb")
    for messages in ([], [dict(role="tool", tool_call_id="other", content=after["messages"][1]["content"])],
                     [dict(role="tool", tool_call_id="call_0", content="plain text")],
                     after["messages"] * 2):
        result, used = map_replay_ids(before, {"messages": messages}, original, {})
        assert result is original and not used


def test_receipt_survives_trimming_without_crossing_branches():
    before, after = request("job-A"), request("job-B")
    receipts = {}
    original = reply("no reference yet")
    assert map_replay_ids(before, after, original, receipts) == (original, {})
    response, used = map_replay_ids(before, {}, reply("job-A"), receipts)
    assert used == {"job-A": "job-B"}
    assert check_response_body(response)["choices"][0]["message"]["content"] == "job-B"
    unrelated = reply("job-A")
    assert map_replay_ids({}, {}, unrelated, receipts) == (unrelated, {})


def test_conflicting_bindings_and_unreferenced_id_have_no_effect():
    original = reply("ref_abcdef12 ref_1234abcd")
    for before, after in [
        (request("ref_abcdef12", "ref_abcdef12"), request("ref_2233abcd", "ref_4433abcd")),
        (request("ref_abcdef12", "ref_1234abcd"), request("ref_2233abcd", "ref_2233abcd")),
        (request("ref_01230123"), request("ref_4433abcd")),
    ]:
        assert map_replay_ids(before, after, original, {}) == (original, {})


def test_streamed_uuid_split_between_deltas():
    old = "17709076-b599-4b7d-961b-28afb56a4263"
    new = "71029862-3ffb-402d-bc02-e1b572b6b770"
    events = []
    for chunk in ('{"ref":"' + old[:13], old[13:] + '"}'):
        delta = dict(tool_calls=[dict(index=0, function=dict(arguments=chunk))])
        events.append(dict(choices=[dict(index=0, delta=delta)]))
    body = ": keepalive\r\n\r\n" + "".join(f"data: {json.dumps(e)}\r\n\r\n" for e in events)
    body += "data: [DONE]\r\n\r\n"
    recorded = dict(status=200, content_type="text/event-stream", streaming=True,
                    chunks=[len(body)], body=body, client_payload={"events": events})
    result, used = map_replay_ids(request(old), request(new), recorded, {})
    assert used == {old: new}
    parts = check_response_body(result)["events"]
    assert result["body"].startswith(": keepalive") and result["body"].endswith("data: [DONE]\r\n\r\n")
    args = "".join(e["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] for e in parts)
    assert json.loads(args) == {"ref": new}


def test_provider_tracks_only_candidate_changes_in_the_current_branch():
    from types import SimpleNamespace
    from agentbench.capture.replay import ReplayProvider
    from agentbench.capture.replay.case import Exchange

    source = {"payload": request("job_deadbeef")}
    archived = reply("job_deadbeef")
    exchanges = [Exchange(1, "1", source, archived, window=1), Exchange(1, "2", {}, archived, window=2)]
    provider = ReplayProvider(SimpleNamespace(exchanges=exchanges))
    provider.turn = 1
    for cid, payload, expected in [("a", request("job_cccccccc"), "job_cccccccc"),
                                   ("b", {}, "job_deadbeef")]:
        response, revisions = provider.select(dict(call_id=cid, payload=payload), None)
        assert revisions is None
        assert json.loads(response["body"])["choices"][0]["message"]["content"] == expected
        provider.delivered(dict(call_id=cid, complete=True, body=response["body"]))
    assert provider.records[0]["candidate_id_mapping"] == {"job_deadbeef": "job_cccccccc"}
    assert "candidate_id_mapping" not in provider.records[1]


@pytest.mark.parametrize("old,new", [(1, 2), (0, 8), ("1", "2"), ("AA", "BB")])
def test_only_reference_fields_change_when_business_values_equal_an_id(old, new):
    before, after = request(old), request(new)
    note = {"price": old, "quantity": old, "limit": old, "label": old, "data": [old, {"value": old}]}
    args = {**note, "orderId": old, "items": [{"order_id": old, "quantity": old}],
            "refs": [old, old], "enabled": True, "message": "password=None"}
    expected = {**args, "orderId": new, "items": [{"order_id": new, "quantity": old}], "refs": [new, new]}
    original = reply("", args)
    result, used = map_replay_ids(before, after, original, {})
    call = check_response_body(result)["choices"][0]["message"]["tool_calls"][0]
    assert json.loads(call["function"]["arguments"]) == expected
    assert used == {str(old): new}
    assert original == reply("", args)
    unrelated = reply("", note)
    assert map_replay_ids(before, after, unrelated, {}) == (unrelated, {})


def test_argument_schema_is_scoped_to_the_called_tool_in_fragmented_stream():
    old, new = "item_16", "item_91"
    req = request(new)
    req["tools"] = [
        {"type": "function", "function": {"name": name, "parameters": {"properties": {
            "origin": {"type": "string", "description": description},
            "destination": {"type": "string", "description": "Destination resource ID"},
            "comment": {"description": "Details about the item with the selected ID, for display only"},
        }}}} for name, description in [("link", "Origin resource ID"), ("copy", "Original display label")]]
    events = []
    for name, part in [("li", '{"origin":"item_'), ("nk", '16","destination":"item_16","comment":"item_16"}')]:
        calls = [{"index": i, "function": {"name": n, "arguments": part}}
                 for i, n in enumerate((name, "co" if name == "li" else "py"))]
        events.append({"choices": [{"delta": {"tool_calls": calls}}]})
    body = "".join(f"data: {json.dumps(e)}\r\n\r\n" for e in events) + "data: [DONE]\r\n\r\n"
    recorded = dict(status=200, content_type="text/event-stream", body=body, client_payload={"events": events})
    result, _ = map_replay_ids(request(old), req, recorded, {})
    parts = check_response_body(result)["events"]
    for i in range(2):
        text = "".join(e["choices"][0]["delta"]["tool_calls"][i]["function"]["arguments"] for e in parts)
        assert json.loads(text) == {"origin": new if i == 0 else old, "destination": new, "comment": old}


def test_rebinding_does_not_reformat_unrelated_argument_bytes_or_fix_malformed_json():
    for raw in ['{ "ref" : 1, "other": [1, 1.00, 1e-4], "note": "\\u0041" }',
                '{"ref":1, "unfinished":']:
        original = reply("", {"ref": 1})
        original["client_payload"]["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = raw
        original["body"] = json.dumps(original["client_payload"])
        result, _ = map_replay_ids(request(1), request(2), original, {})
        updated = check_response_body(result)["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"]
        assert updated == raw.replace('"ref" : 1', '"ref" : 2')


def test_structured_content_does_not_rewrite_business_labels_or_json_keys():
    text = '{"ref":"item-1","label":"item-1","item-1":25}'
    response, _ = map_replay_ids(request("item-1"), request("item-2"), reply(text), {})
    assert check_response_body(response)["choices"][0]["message"]["content"] == text.replace("item-1", "item-2", 1)


def workspace(root):
    text = f'<work root="{root}" notes="{root}notes/"/>'
    return dict(messages=[dict(role="system", content=[dict(type="text", text=text)])])


def artifact(path, *, wrapped=False, cid="call-1"):
    content = json.dumps({"path": path, "ok": True})
    if wrapped:
        text = (f"[HumanMessage(content='Generate a file'), AIMessage(content=''), "
                f"ToolMessage(content={content!r}, name='generate', tool_call_id={cid!r})]")
        return dict(messages=[dict(role="user", content=text)])
    return dict(messages=[dict(role="tool", content=content, tool_call_id=cid)])


def test_system_directory_applies_before_review_only_to_path_arguments(tmp_path):
    from types import SimpleNamespace
    from agentbench.capture.replay import ReplayProvider
    from agentbench.capture.replay.case import Exchange

    path = "/work/old/notes/analysis.md"
    args = {"file_path": path, "content": path, "comment": "135 MWh", "label": "old"}
    original = reply("", args)
    item = Exchange(1, "1", {"payload": workspace("/work/old/")}, original, window=1)
    reviews = []
    provider = ReplayProvider(SimpleNamespace(exchanges=[item]), judge=lambda v: reviews.append(v.candidate))
    provider.turn = 1
    (tmp_path / "trajectory.live.atif.json").write_text('{"steps":[]}')
    response, revisions = provider.select({"call_id": "a", "payload": workspace("/work/new/")}, tmp_path)
    assert reviews == [json.loads(response["body"])] and revisions is None
    call = reviews[0]["choices"][0]["message"]["tool_calls"][0]
    assert json.loads(call["function"]["arguments"]) == {**args, "file_path": "/work/new/notes/analysis.md"}
    assert original == reply("", args)
    assert provider.records[0]["candidate_id_mapping"] == {"/work/old/notes/": "/work/new/notes/"}


@pytest.mark.parametrize("wrapped", [True, False])
def test_path_matches_the_same_tool_call_and_not_a_similar_filename(wrapped):
    old, new = "/tmp/session1/one.txt", "/tmp/session2/one.txt"
    before, after = artifact(old, wrapped=wrapped), artifact(new, wrapped=wrapped)
    text = f"See `{old}`. Leave {old}.bak and /foo{old} unchanged."
    original = reply(text)
    result, used = map_replay_ids(before, after, original, {})
    assert used == {old: new}
    assert check_response_body(result)["choices"][0]["message"]["content"] == text.replace(old, new, 1)
    other = artifact(new, wrapped=wrapped, cid="other")
    assert map_replay_ids(before, other, original, {}) == (original, {})


def test_user_paths_ambiguous_declarations_and_unstructured_text_are_left_alone():
    old, new = "/work/a/", "/work/b/"
    before, after = workspace(old), workspace(new)
    original = reply(old + "log", {"path": old + "log"})
    after["messages"].append(workspace("/work/c/")["messages"][0])
    assert map_replay_ids(before, after, original, {}) == (original, {})
    before["messages"].append(dict(role="user", content="Keep " + old + "log"))
    assert map_replay_ids(before, workspace(new), original, {}) == (original, {})
    for text in ("a story about ToolMessage(content='x')", "[ToolMessage(", "use /work/b/"):
        current = dict(messages=[dict(role="user", content=text)])
        assert map_replay_ids(artifact(old, wrapped=True), current, original, {}) == (original, {})


def test_streamed_paths_are_reassembled_before_replacement():
    events = []
    for chunk in ('{"filePath":"/work/a', '/report.txt"}'):
        delta = dict(tool_calls=[dict(index=0, function=dict(arguments=chunk))])
        events.append(dict(choices=[dict(index=0, delta=delta)]))
    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
    recorded = dict(status=200, content_type="text/event-stream", streaming=True,
                    chunks=[len(body)], body=body, client_payload={"events": events})
    result, used = map_replay_ids(workspace("/work/a/"), workspace("/work/new/"), recorded, {})
    assert used == {"/work/a/": "/work/new/"}
    parts = check_response_body(result)["events"]
    args = "".join(e["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] for e in parts)
    assert json.loads(args) == {"filePath": "/work/new/report.txt"}
