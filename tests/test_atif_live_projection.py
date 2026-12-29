"""The shared ATIF package consumes trace events without a run directory or a worker."""
import json

import pytest

harbor = pytest.importorskip("harbor.models.trajectories")

from agentbench.observe.choices import mailbox_turn
from agentbench.trajectory.atif import TraceBuffer, generate_trajectory
from agentbench.trajectory.atif.slim import iter_pointers
from agentbench.trajectory.atif.tool_sets import check_tool_sets


def event(name, call_id="a", **data):
    return {"event": name, "run_id": "run", "timestamp": "2026-01-02T03:04:05Z",
            "data": {"call_id": call_id, **data}}


def reply(text, *tools):
    return {"choices": [{"message": {"role": "assistant", "content": text, "tool_calls": list(tools)}}]}


def call(cid="tool"):
    return {"id": cid, "function": {"name": "lookup", "arguments": '{"city": "Paris"}'}}


def snapshot(p):
    doc = generate_trajectory(p)
    assert doc["schema_version"] == "ATIF-v1.8"
    assert doc == harbor.Trajectory.model_validate(doc).to_json_dict()
    check_tool_sets(doc)
    return doc, doc["extra"]["abb"]


@pytest.mark.parametrize("source", ["llm_response", "client_response"])
def test_client_call_identity_is_shared_with_offline_reader(source):
    p = TraceBuffer("run", "gemini-cli")
    p.turn(1, "start")
    p.event(event("llm_request", mode="replace", payload={}))
    payload = {"client_payload" if source == "client_response" else "payload": reply("", call())}
    p.event(event(source, complete=True, **payload))
    for pos, output in enumerate(("preliminary", "final")):
        update = {"sessionUpdate": "tool_call_update", "toolCallId": "lookup__tool",
                  "status": "completed", "rawOutput": output}
        p.event({"event": "session_update", "data": {"session_id": "s", "update": update}},
                file="steps/0001/acp-events.jsonl", line=pos + 1)
    doc, abb = snapshot(p)
    assert not abb.get("unassigned_records")
    step = doc["steps"][-1]
    assert step["tool_calls"][0]["tool_call_id"] == "lookup__tool"
    assert step["observation"]["results"][0]["content"] == "final"


def test_receipt_protocol_requires_a_complete_prompt_and_matching_arguments():
    from tests.test_atif_receipts import sample, event as acp_event
    p = TraceBuffer("run", "opencrabs")
    p.turn(1, "read f")
    _, events = sample()
    p.event(events[0])
    p.event(acp_event(2, "llm_request", call_id="a", payload={}), line=1)
    tool = {"id": "m", "function": {"name": "read", "arguments": '{"path":"f"}'}}
    answer = reply("", tool)
    answer["choices"][0]["finish_reason"] = "tool_calls"
    p.event(acp_event(3, "llm_response", call_id="a", payload=answer), line=2)
    for row in events[1:-1]:
        p.event(row)
    before, root = snapshot(p)
    assert "observation" not in before["steps"][-1]
    assert root["unassigned_records"][0]["content"] == "ok"
    p.event(events[-1])
    after, _ = snapshot(p)
    result, = after["steps"][-1]["observation"]["results"]
    assert result["source_call_id"] == "m" and result["extra"]["abb"]["acp_tool_call_id"] == "a"


def test_empty_and_preflight_do_not_invent_user_turns():
    p = TraceBuffer("run", "agent")
    assert generate_trajectory(p) is None
    p.event(event("llm_request", payload={"messages": [{"role": "user", "content": "make a title"}]}))
    assert generate_trajectory(p) is None
    p.event(event("llm_response", payload=reply("title")))
    doc, _ = snapshot(p)
    assert [s["source"] for s in doc["steps"]] == ["agent"]
    assert doc["steps"][0]["extra"]["abb"]["model_input_delta"][0]["content"] == "make a title"


def test_pending_context_inventory_and_request_order_survive_concurrent_responses():
    p = TraceBuffer("run", "agent")
    p.turn(1, "ask")
    tools = [{"name": "lookup", "parameters": {"type": "object"}}]
    messages = [{"role": "system", "content": "rules"}, {"role": "user", "content": "ask"}]
    p.event(event("llm_request", model="m", payload={"messages": messages, "tools": tools},
                  raw_body="do not copy", source_payload={"raw": "do not copy"}), line=1)
    p.event(event("llm_request", "b", payload={"messages": messages, "tools": tools}), line=2)
    first, abb = snapshot(p)
    assert abb["tool_sets"] == {"T1": tools}
    assert [r["tools_ref"] for r in abb["pending_requests"]] == ["T1", "T1"]
    assert [r["call_id"] for r in abb["pending_requests"]] == ["a", "b"]
    assert "do not copy" not in json.dumps(first)
    assert sum(s["source"] == "system" and s["message"] == "rules" for s in first["steps"]) == 1
    user, = [s for s in first["steps"] if s["source"] == "user"]
    assert mailbox_turn(user) == 1
    first["extra"]["abb"]["tool_sets"].clear()
    p.event(event("llm_response", "b", payload=reply("second")), line=3)
    interim, waiting = snapshot(p)
    assert waiting["tool_sets"] == {"T1": tools}
    assert [r["call_id"] for r in waiting["pending_requests"]] == ["a"]
    event_id = interim["steps"][-1]["extra"]["abb"]["event_id"]
    p.event(event("llm_response", payload=reply("first")), line=4)
    p.turn(2, "ask")
    doc, final = snapshot(p)
    assert not final["pending_requests"]
    responses = [s for s in doc["steps"] if s["source"] == "agent"]
    assert [s["message"] for s in responses] == ["first", "second"]
    assert responses[1]["extra"]["abb"]["event_id"] == event_id
    assert responses[0]["extra"]["abb"]["event_id"] == abb["pending_requests"][0]["event_id"]
    assert responses[0]["extra"]["abb"]["evidence"] == [
        {"file": "logs/network.jsonl", "line": i} for i in (1, 4)]
    assert doc["steps"][-1]["message"] == "ask"
    assert doc["steps"][-1]["extra"]["abb"]["event_id"] != user["extra"]["abb"]["event_id"]


@pytest.mark.parametrize("reverse", [False, True])
def test_client_payload_has_priority_but_upstream_metrics_survive(reverse):
    p = TraceBuffer("run", "agent")
    p.turn(1, "start")
    p.event(event("llm_request", payload={"model": "provider"}))
    wire = event("llm_response", payload={**reply("upstream"), "usage": {"prompt_tokens": 9}},
                 client_payload=reply("translated"))
    client = event("client_response", complete=True, client_payload=reply("delivered", call()), body="raw")
    for row in ([client, wire] if reverse else [wire, client]):
        p.event(row)
    doc, _ = snapshot(p)
    _, step = doc["steps"]
    assert step["message"] == "delivered"
    assert step["metrics"] == {"prompt_tokens": 9}
    assert step["model_name"] == "provider"
    assert step["tool_calls"][0]["arguments"] == {"city": "Paris"}
    assert "upstream" not in json.dumps(doc)


def test_open_stream_stays_hidden_and_an_unfinished_reply_is_a_labelled_step():
    p = TraceBuffer("run", "agent")
    p.turn(1, "start")
    p.event(event("llm_request", payload={"stream": True}))
    frame = {"choices": [{"delta": {"content": "part"}}]}
    p.event(event("llm_delta", payload=frame, sequence=1))
    assert "part" not in json.dumps(snapshot(p)[0])
    p.event(event("llm_response", streaming=True, payload={"events": [frame]}))
    doc, root = snapshot(p)
    cut = doc["steps"][-1]
    assert cut["message"] == "part" and cut["extra"]["abb"]["reply_status"] == "interrupted"
    assert root["issues"][-1]["code"] == "interrupted_model_response" and not root["pending_requests"]
    p.event(event("client_response", streaming=True, complete=True, client_payload={
        "events": [frame, {"choices": [{"delta": {"content": " two"}, "finish_reason": "stop"}]}]}))
    doc, abb = snapshot(p)
    assert doc["steps"][-1]["message"] == "part two"
    assert "reply_status" not in doc["steps"][-1]["extra"]["abb"]
    assert not abb["pending_requests"]


def test_failed_and_unmatched_exchanges_do_not_become_agent_steps():
    p = TraceBuffer("run", "agent")
    p.turn(1, "start")
    p.event(event("llm_request", payload={"tools": []}))
    p.event(event("llm_response", payload={"error": "untrusted body"}, status=503))
    p.event(event("llm_error", error="untrusted body", error_code="transport_error"))
    p.event(event("llm_response", "unmatched", payload=reply("untrusted body")))
    p.event({**event("llm_request", "foreign", payload={}), "run_id": "another"})
    doc, abb = snapshot(p)
    assert len(doc["steps"]) == 1 and "untrusted body" not in json.dumps(doc)
    assert not abb["pending_requests"]
    assert abb["failed_requests"][0]["error_code"] == "transport_error"
    assert abb["issues"]


def test_tool_history_is_visible_before_response_without_implying_execution():
    p = TraceBuffer("run", "agent")
    p.turn(1, "start")
    p.event(event("llm_request", payload={}))
    p.event(event("llm_response", payload=reply("", call())))
    messages = [{"role": "assistant", "tool_calls": [call()]},
                {"role": "tool", "tool_call_id": "tool", "content": "history result"}]
    p.event(event("llm_request", "b", payload={"messages": messages}))
    doc, abb = snapshot(p)
    additions = abb["pending_requests"][0]["model_input_delta"]
    assert additions == [{"role": "tool", "tool_call_id": "tool", "message_index": 1,
                          "content": "history result"}]
    assert "observation" not in doc["steps"][1]
    p.event(event("llm_response", "b", payload=reply("done")))
    doc, _ = snapshot(p)
    assert doc["steps"][2]["extra"]["abb"]["model_input_delta"] == [{**additions[0], "source_step_id": 2}]
    assert doc["steps"][1]["tool_calls"][0]["extra"]["abb"]["model_result_refs"] == [
        {"step_id": 3, "message_index": 1}]
    assert "source_step_id" not in additions[0]
    assert "observation" not in doc["steps"][1]


@pytest.mark.parametrize("payload", [
    {"input": [{"type": "function_call_output", "call_id": "tool", "output": "visible"}]},
    {"messages": [{"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "tool", "content": [{"type": "text", "text": "visible"}]}]}]},
])
def test_native_tool_messages_are_projected_as_new_inputs(payload):
    p = TraceBuffer("run", "agent")
    p.turn(1, "start")
    p.event(event("llm_request", payload=payload))
    _, abb = snapshot(p)
    item, = abb["pending_requests"][0]["model_input_delta"]
    assert (item["role"], item["tool_call_id"], item["content"]) == ("tool", "tool", "visible")


@pytest.mark.parametrize("error", [False, True])
def test_verified_span_attaches_once_with_status_and_keeps_evidence(error):
    p = TraceBuffer("run", "agent")
    p.turn(1, "start")
    p.event(event("llm_request", payload={}))
    p.event(event("llm_response", payload=reply("", call())))
    evidence = "steps/0001/framework.jsonl"
    start = {"span_id": "s", "kind": "tool", "name": "lookup", "tool_call_id": "tool"}
    p.event({"event": "span_start", "run_id": "invocation", "data": start}, file=evidence, line=2)
    assert "observation" not in snapshot(p)[0]["steps"][-1]
    end = {"error": "failed"} if error else {"output": "ok"}
    p.event({"event": "span_error" if error else "span_end", "run_id": "invocation",
             "data": {"span_id": "s", **end}}, file=evidence, line=4)
    doc, _ = snapshot(p)
    result, = doc["steps"][-1]["observation"]["results"]
    assert result["source_call_id"] == "tool"
    assert result["content"] == ("failed" if error else "ok")
    assert result["extra"]["abb"]["execution_status"] == ("error" if error else "succeeded")
    assert result["extra"]["abb"]["evidence"] == [{"file": evidence, "line": i} for i in (2, 4)]
    # A repeated identifier invalidates the earlier unique association.
    p.event(event("llm_request", "b", payload={}))
    p.event(event("llm_response", "b", payload=reply("", call())))
    doc, abb = snapshot(p)
    assert all("observation" not in step for step in doc["steps"])
    assert abb["issues"]


def test_acp_tool_result_needs_terminal_status_and_unambiguous_session():
    p = TraceBuffer("run", "agent")
    p.turn(1, "start")
    p.event(event("llm_request", payload={}))
    p.event(event("llm_response", payload=reply("", call())))

    def report(session, status):
        update = {"sessionUpdate": "tool_call_update", "toolCallId": "tool",
                  "status": status, "rawOutput": "acp result"}
        p.event({"event": "session_update", "data": {"session_id": session, "update": update}},
                file="steps/0001/acp-events.jsonl", line=2)

    report("session", "in_progress")
    assert "observation" not in snapshot(p)[0]["steps"][-1]
    report("session", "completed")
    result, = snapshot(p)[0]["steps"][-1]["observation"]["results"]
    assert result["content"] == "acp result"
    report("other", "completed")
    assert "observation" not in snapshot(p)[0]["steps"][-1]


@pytest.mark.parametrize("mode", ["unary", "sse", "array"])
def test_google_client_response_shapes(mode):
    p = TraceBuffer("run", "agent")
    p.turn(1, "ask")
    response = {"functionResponse": {"id": "in", "name": "lookup", "response": {"value": "earlier"}}}
    p.event(event("llm_request", payload={"contents": [{"parts": [response]}]}))
    p.event(event("llm_response", payload=reply("upstream")))
    parts = [{"text": "Hello"}, {"text": " world"},
             {"functionCall": {"name": "check", "id": "out", "args": {"ok": True}}}]
    candidate = {"candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": "STOP"}]}
    if mode == "unary":
        payload = candidate
    else:
        frames = [{"candidates": [{"content": {"parts": [part]}, "index": 0}]} for part in parts]
        frames[-1]["candidates"][0]["finishReason"] = "STOP"
        frames.append({"usageMetadata": {"promptTokenCount": 13, "candidatesTokenCount": 8}})
        payload = frames if mode == "array" else {"events": frames}
    p.event(event("client_response", complete=True, streaming=mode != "unary", client_payload=payload),
            file="logs/client_responses/a.json")
    doc, abb = snapshot(p)
    assert not abb["pending_requests"]
    user, step = doc["steps"]
    assert user["source"] == "user" and step["message"] == "Hello world"
    assert step["tool_calls"] == [{"tool_call_id": "out", "function_name": "check", "arguments": {"ok": True}}]
    if mode != "unary":
        assert step["metrics"] == {"prompt_tokens": 13, "completion_tokens": 8}
    info = step["extra"]["abb"]
    assert info["response_evidence"] == "client"
    assert {"file": "logs/client_responses/a.json", "line": None} in info["evidence"]
    assert info["model_input_delta"][0]["tool_call_id"] == "in"


@pytest.mark.parametrize("frames, message", [
    ([{"done": False, "response": "Hi"}, {"done": True, "response": " there"}], "Hi there"),
    ([{"type": "message_start", "message": {"role": "assistant"}},
      {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": "hi"}},
      {"type": "message_stop"}], "hi"),
    ([{"type": "response.output_text.delta", "output_index": 0, "delta": "yes"},
      {"type": "response.completed", "response": {"status": "completed"}}], "yes"),
])
def test_complete_native_stream_and_sidecar_gap(frames, message):
    p = TraceBuffer("run", "agent")
    p.turn(1, "start")
    p.event(event("llm_request", payload={}))
    p.event(event("llm_response", streaming=True, payload={"events": frames}))
    doc, _ = snapshot(p)
    assert doc["steps"][-1]["message"] == message
    p.event(event("client_response", complete=False, gap="capture_failed", body="not delivered"))
    doc, abb = snapshot(p)
    assert len(doc["steps"]) == 1 and abb["pending_requests"][0]["status"] == "incomplete"
    assert "not delivered" not in json.dumps(doc)


def test_mirrored_acp_observation_is_not_counted_twice_or_assigned_across_sessions():
    p = TraceBuffer("run", "agent")
    p.turn(1, "start")
    p.event(event("llm_request", payload={}, native_session_id="s"))
    p.event(event("llm_response", payload=reply("", call())))
    for name, fields in (("span_start", {"kind": "tool"}), ("span_end", {"output": "result"})):
        p.event({"event": name, "data": {"span_id": "span", "tool_call_id": "tool", **fields}},
                file="steps/0001/framework.jsonl", line=1 if name == "span_start" else 2)
    update = {"sessionUpdate": "tool_call_update", "toolCallId": "tool", "status": "completed",
              "rawOutput": "result"}
    p.event({"event": "session_update", "data": {"session_id": "s", "update": update}},
            file="steps/0001/acp-events.jsonl", line=4)
    doc, _ = snapshot(p)
    result, = doc["steps"][-1]["observation"]["results"]
    assert result["extra"]["abb"]["sources"] == ["trace", "acp"]
    assert len(list(iter_pointers(result["extra"]["abb"]["evidence"]))) == 3


def test_unstored_client_response_is_neither_evidence_nor_an_assistant_step():
    p = TraceBuffer("run", "agent")
    question = {"question": "hello", "authorization": "simulation-token"}
    p.turn(1, question)
    p.event(event("llm_request", payload={"tools": []}), line=1)
    p.event(event("client_response", complete=True, gap="storage_failed", client_payload=reply("missing")),
            file="logs/client_responses/a.json")
    doc, abb = snapshot(p)
    assert json.loads(doc["steps"][0]["message"]) == question
    assert len(doc["steps"]) == 1
    request, = abb["pending_requests"]
    assert request["gap"] == "storage_failed"
    assert request["evidence"] == [{"file": "logs/network.jsonl", "line": 1}]


def test_tool_call_id_only_on_the_terminal_span_and_foreign_invocation():
    p = TraceBuffer("run", "agent")
    p.turn(1, "start")
    p.event(event("llm_request", payload={}, input_id="0001"))
    p.event(event("llm_response", payload=reply("", call())))
    for number in ("0002", "0001"):
        folder = f"steps/{number}/framework.jsonl"
        p.event({"event": "span_start", "data": {"kind": "tool", "input_id": number, "span_id": "s"}},
                file=folder, line=1)
        p.event({"event": "span_end", "data": {"span_id": "s", "tool_call_id": "tool", "output": number}},
                file=folder, line=2)
    doc, abb = snapshot(p)
    item, = doc["steps"][-1]["observation"]["results"]
    assert item["content"] == "0001"
    assert len(abb["unassigned_records"]) == 1


@pytest.mark.parametrize("mismatch", ["duplicate_request", "conflicting_request_identity"])
def test_conflicting_call_identity_prevents_attribution(mismatch):
    p = TraceBuffer("run", "agent")
    p.turn(1, "start")
    p.event(event("llm_request", payload={"tools": []}, input_id="0001"))
    if mismatch == "duplicate_request":
        p.event(event("llm_request", payload={}, input_id="0001"))
    p.event(event("llm_response", payload=reply("not attributable"),
                  input_id="0002" if mismatch == "conflicting_request_identity" else "0001"))
    doc, abb = snapshot(p)
    assert "not attributable" not in json.dumps(doc["steps"])
    held, = abb["unconfirmed_replies"]
    assert held["message"] == "not attributable" and held["reason"] == mismatch
    assert any(i["code"] == mismatch for i in abb["issues"])


def test_malformed_tool_call_stays_on_its_step_in_recorded_form():
    p = TraceBuffer("run", "agent")
    p.turn(1, "start")
    p.event(event("llm_request", payload={}))
    malformed = {"id": "bad", "function": {"name": "lookup", "arguments": '{"city":'}}
    p.event(event("llm_response", payload=reply("", malformed)))
    doc, abb = snapshot(p)
    step = doc["steps"][-1]
    assert step["source"] == "agent" and "tool_calls" not in step
    assert step["extra"]["abb"]["malformed_tool_calls"] == [
        {"id": "bad", "name": "lookup", "arguments": '{"city":'}]
    assert not abb["pending_requests"]
    assert abb["issues"][0]["code"] == "incomplete_tool_call"


def test_directory_and_trace_use_the_same_resolver_and_assembler(tmp_path, monkeypatch):
    from agentbench.trajectory.atif import export
    from tests.test_atif_acp_otel import attempt, call_span, tool_span

    tool = tool_span(2, "tool", "lookup", {"city": "Paris"}, "42")
    attempt(tmp_path, [call_span(calls=[("tool", "lookup", {"city": "Paris"})]), tool])
    used = []
    resolver, assembler = export.resolve_hierarchy, export.assemble_atif

    def resolve(bundle, **options):
        used.append(("resolve", bundle.source))
        return resolver(bundle, **options)

    def assemble(bundle, graph, metadata):
        used.append(("assemble", bundle.source))
        return assembler(bundle, graph, metadata)

    monkeypatch.setattr(export, "resolve_hierarchy", resolve)
    monkeypatch.setattr(export, "assemble_atif", assemble)
    final = generate_trajectory(tmp_path)
    p = TraceBuffer("run", "agent", target=json.loads((tmp_path / "request/target.json").read_text()))
    p.turn(1, "hello")
    p.event(event("llm_request", payload={}))
    p.event(event("client_response", complete=True, client_payload=reply("hi there", call())))
    p.event(tool, file="otel/spans.jsonl", line=2)
    live, _ = snapshot(p)
    assert used == [("resolve", "acp_otel"), ("assemble", "acp_otel")] * 2
    for doc in (final, live):
        step, = [step for step in doc["steps"] if step.get("tool_calls")]
        assert step["tool_calls"][0]["arguments"] == {"city": "Paris"}
        result, = step["observation"]["results"]
        assert (result["source_call_id"], result["content"]) == ("tool", "42")
    assert generate_trajectory(p.evidence()) == live


def test_span_evidence_cannot_replace_delivery_or_cross_sessions():
    from tests.test_atif_acp_otel import call_span, tool_span

    p = TraceBuffer("run", "agent")
    p.turn(1, "hello")
    p.event(event("llm_request", payload={}))
    p.event(call_span(text="upstream"), file="otel/spans.jsonl", line=1)
    prefix, _ = snapshot(p)
    assert len(prefix["steps"]) == 1
    p.event(event("client_response", complete=True, client_payload=reply("delivered", call())))
    tool = tool_span(2, "tool", "lookup", {}, "real result")
    p.event({**tool, "context": {"run_id": "another"}}, file="otel/spans.jsonl", line=2)
    assert "observation" not in snapshot(p)[0]["steps"][-1]
    p.event(tool, file="otel/spans.jsonl", line=3)
    p.event(tool, file="otel/spans.jsonl", line=4)
    doc, root = snapshot(p)
    assert len(prefix["steps"]) == 1
    assert not root["issues"]
    assert doc["steps"][-1]["message"] == "delivered"
    result, = doc["steps"][-1]["observation"]["results"]
    assert result["content"] == "real result"
    assert result["extra"]["abb"]["evidence"] == [{"file": "otel/spans.jsonl", "line": 3}]
    p.event(tool_span(3, "tool", "lookup", {}, "other"), file="otel/spans.jsonl", line=5)
    doc, root = snapshot(p)
    assert "observation" not in doc["steps"][-1]
    assert any(issue["code"] == "tool_ambiguous" for issue in root["issues"])


def test_mirrored_otel_and_acp_do_not_duplicate_a_tool():
    from tests.test_atif_acp_otel import tool_span

    p = TraceBuffer("run", "agent")
    p.turn(1, "lookup")
    p.event(event("llm_request", payload={}))
    p.event(event("client_response", complete=True, client_payload=reply("", call())))
    update = {"sessionUpdate": "tool_call_update", "toolCallId": "tool",
              "status": "completed", "rawOutput": "preview"}
    p.event({"event": "session_update", "data": {"session_id": "s", "update": update}},
            file="steps/0001/acp-events.jsonl", line=2)
    p.event(tool_span(2, "tool", "lookup", {}, "full result"), file="otel/spans.jsonl", line=4)
    doc, root = snapshot(p)
    result, = doc["steps"][-1]["observation"]["results"]
    assert not root.get("unassigned_records")
    assert result["content"] == "full result"
    assert result["extra"]["abb"]["sources"] == ["trace", "acp"]
    assert len(result["extra"]["abb"]["evidence"]) == 2


def test_checkpoint_cannot_see_later_replies_or_tool_sets():
    p = TraceBuffer("run", "agent")
    p.turn(1, "hello")
    p.event(event("llm_request", payload={"tools": [{"name": "one"}]}), line=1)
    before = p.evidence()
    initial = generate_trajectory(before)
    p.event(event("client_response", complete=True, client_payload=reply("hello")),
            file="logs/client_responses/a.json")
    p.event(event("llm_request", "b", payload={"tools": [{"name": "two"}]}), line=3)
    assert generate_trajectory(before) == initial
    assert len(snapshot(p)[1]["tool_sets"]) == 2


def test_late_handler_supersedes_only_its_parent_dispatch():
    from tests.test_atif_acp_otel import tool_span

    p = TraceBuffer("run", "agent")
    p.turn(1, "lookup")
    p.event(event("llm_request", payload={}))
    p.event(event("client_response", complete=True, client_payload=reply("", call())))
    parent = tool_span(1, "tool", "lookup", {}, "dispatcher")
    child = tool_span(2, "tool", "lookup", {}, "handler", parent=1)
    for i, (row, name) in enumerate(((parent, "runtime.tool.call"), (child, "runtime.tool.handler")), 1):
        row["scope"]["name"] = "docker-agent"
        row["span"]["name"] = name
        p.event(row, file="otel/spans.jsonl", line=i)
        doc, root = snapshot(p)
        result, = doc["steps"][-1]["observation"]["results"]
        assert result["content"] == ("dispatcher" if i == 1 else "handler")
        assert not root.get("unassigned_records")


def test_docker_live_alias_requires_native_receipt_and_keeps_both_ids():
    from tests.test_atif_receipts import docker_sample, event as acp_event
    from tests.test_atif_acp_otel import tool_span

    p = TraceBuffer("run", "docker-agent")
    p.turn(1, "read f")
    _, events, _ = docker_sample()
    p.event(events[0])
    p.event(acp_event(2, "llm_request", call_id="a", payload={}), line=1)
    tool = {"id": "m", "function": {"name": "read", "arguments": '{"path":"f"}'}}
    answer = reply("", tool)
    answer["choices"][0]["finish_reason"] = "tool_calls"
    p.event(acp_event(3, "client_response", call_id="a", client_payload=answer, complete=True),
            file="logs/client_responses/a.json")
    for row in events[1:-1]:
        p.event(row)
    before, root = snapshot(p)
    assert "observation" not in before["steps"][-1]
    assert root["unassigned_records"]
    p.event(tool_span(2, "m", "read", {"path": "f"}, "ok"), file="otel/spans.jsonl", line=1)
    for done in (False, True):
        if done:
            p.event(events[-1])
        doc, root = snapshot(p)
        assert not root.get("unassigned_records")
        result, = doc["steps"][-1]["observation"]["results"]
        assert result["source_call_id"] == "m" and result["content"] == "ok"
        metadata = result["extra"]["abb"]
        assert metadata["sources"] == ["trace", "acp"]
        assert metadata["acp_tool_call_id"] == "a" and metadata["tool_id_protocol"] == "docker_agent"


def test_failed_operation_inside_a_successful_span_requires_the_matching_consumer():
    from tests.test_atif_receipts import failed_operation, event as acp_event
    from tests.test_atif_acp_otel import tool_span
    from agentbench.trajectory.evidence.clock import clock

    p = TraceBuffer("run", "docker-agent")
    p.turn(1, "read f")
    models, events, tools = failed_operation()
    p.event(events[0])
    p.event(acp_event(2, "llm_request", call_id="a", payload={}), line=1)
    emitted = models[1]["input"]["messages"][0]["tool_calls"][0]
    answer = reply("", emitted)
    answer["choices"][0]["finish_reason"] = "tool_calls"
    p.event(acp_event(3, "client_response", call_id="a", client_payload=answer, complete=True),
            file="logs/client_responses/a.json")
    for i, row in enumerate(events[1:-1], 1):
        p.event(row, file="steps/0001/acp-events.jsonl", line=i)
    span = tool_span(2, "m", "read", {"path": "f"}, "receipt")
    span["span"].update(status={"code": 1}, startTimeUnixNano=str(clock(tools[0]["started_at"])["unix_nano"]),
                        endTimeUnixNano=str(clock(tools[0]["ended_at"])["unix_nano"]))
    p.event(span, file="otel/spans.jsonl", line=1)
    assert snapshot(p)[1]["unassigned_records"]
    p.event(acp_event(7, "llm_request", call_id="b", payload=models[1]["input"]), line=3)
    p.event(acp_event(8, "client_response", call_id="b", client_payload=reply("finished"), complete=True),
            file="logs/client_responses/b.json")
    for done in (False, True):
        if done:
            p.event(events[-1])
        doc, root = snapshot(p)
        assert not root.get("unassigned_records")
        result, = [r for step in doc["steps"] for r in step.get("observation", {}).get("results", [])]
        assert result["source_call_id"] == "m" and result["content"] == "receipt"
        metadata = result["extra"]["abb"]
        assert metadata["execution_status"] == "error" and metadata["acp_tool_call_id"] == "a"
        assert metadata["reported_statuses"] == {"trace": "succeeded", "acp": "failed"}
        assert metadata["sources"] == ["trace", "acp"]
        assert {(ref["file"], ref["line"]) for ref in iter_pointers(metadata["evidence"])} == {
            ("otel/spans.jsonl", 1), ("logs/network.jsonl", 3),
            *(("steps/0001/acp-events.jsonl", i) for i in (1, 2, 3))}


@pytest.mark.parametrize("summary, expected, field", [
    ([], "recorded thought", "content"),
    ([{"type": "summary_text", "text": "recorded summary"}], "recorded summary", "summary"),
])
def test_responses_reasoning_is_normalized_across_wire_framework_and_delivery(summary, expected, field):
    from agentbench.trajectory.content import model_output, framework_output

    item = {"type": "reasoning", "summary": summary, "encrypted_content": "opaque",
            "content": [{"type": "reasoning_text", "text": "recorded thought"},
                        {"type": "encrypted", "text": "opaque"}]}
    answer = {"status": "completed", "output": [item, {"type": "message", "content": [
        {"type": "output_text", "text": "answer"}]}]}
    native = framework_output({"generations": [[{"message": {"additional_kwargs": {"reasoning": item}}}]]})
    for output in (model_output(answer), native):
        assert output["reasoning"] == expected and output["reasoning_source"] == "reasoning." + field
    p = TraceBuffer("run", "agent", require_client=True)
    p.turn(1, "start")
    p.event(event("llm_request", payload={}))
    p.event(event("llm_response", payload=answer))
    before, root = snapshot(p)
    assert len(before["steps"]) == 1 and len(root["pending_requests"]) == 1
    held, = root["unconfirmed_replies"]
    assert held["reasoning"] == expected and held["reason"] == "no_client_response"
    p.event(event("client_response", complete=True, client_payload=answer), file="logs/client_responses/a.json")
    doc, root = snapshot(p)
    step = doc["steps"][-1]
    assert step["message"] == "answer" and step["reasoning_content"] == expected
    assert "unconfirmed_replies" not in root
    assert step["extra"]["abb"]["reasoning_source"] == "reasoning." + field
    assert not root["pending_requests"] and "opaque" not in json.dumps(doc)


def test_responses_reasoning_stream_does_not_mutate_frame_evidence():
    from agentbench.trajectory.content import model_output

    payload = {"events": [
        {"type": "response.output_item.added", "output_index": 0,
         "item": {"type": "reasoning", "summary": [], "content": []}},
        {"type": "response.reasoning_text.delta", "output_index": 0, "content_index": 0, "delta": "a"},
        {"type": "response.reasoning_text.delta", "output_index": 0, "content_index": 0, "delta": "b"},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]}
    assert model_output(payload)["reasoning"] == "ab"
    assert model_output(payload)["reasoning"] == "ab"
    assert payload["events"][0]["item"]["content"] == []


def _overlay(native, responses):
    from pathlib import Path
    from agentbench.trajectory.atif.capture import apply_delivery
    from agentbench.trajectory.atif.contracts import EvidenceBundle

    bundle = EvidenceBundle(Path(), {"run_id": "run", "agent_id": "agent"}, {}, [], native, [], {}, [], [])
    events = []
    for cid, response in responses.items():
        events.extend([
            {"file": "logs/network.jsonl", "line": len(events) + 1,
             "raw": event("llm_request", cid, payload={}, input_id="a")},
            {"file": f"logs/client_responses/{cid}.json", "line": None,
             "raw": event("client_response", cid, complete=True, client_payload=response)},
        ])
    apply_delivery(bundle, events, [(1, "go", 0)])
    return bundle


def _native(identifier, response, **fields):
    from agentbench.trajectory.content import model_output
    return {"id": identifier, "span": identifier, "source": "agent_native", "kind": "model",
            "input": {"messages": ["native"]}, "output": model_output(response),
            "evidence": [{"file": "otel/spans.jsonl", "line": 1}], **fields}


@pytest.mark.parametrize("conflict", [
    "repeated_delivery", "repeated_native", "scope", "run", "conflicting_id", "arguments", "other_pending", "repeated_tool",
])
def test_delivery_assignment_requires_compatible_unique_evidence(conflict):
    response = reply("same")
    responses = {"a": response}
    native = [_native("span", response)]
    if conflict == "repeated_delivery":
        responses["b"] = response
        native[0].update(call_id="a", paired_by_content=True)
    elif conflict == "repeated_native":
        native.append(_native("other", response))
    elif conflict == "scope":
        native[0].update(input_id="foreign", call_id="a")
    elif conflict == "run":
        native[0].update(run_id="foreign", call_id="a")
    elif conflict == "conflicting_id":
        native[0].update(call_id="other")
    elif conflict == "other_pending":
        native[0].update(call_id="pending", paired_by_content=True)
    elif conflict == "repeated_tool":
        native = [_native("span", reply("", call()))]
        responses = {"a": reply("", call()), "b": reply("", call())}
    else:
        native = [_native("span", reply("", call()))]
        other = call()
        other["function"]["arguments"] = '{"city":"London"}'
        responses["a"] = reply("", other)
    result = _overlay(native, responses)
    assert len(result.models) == len(responses)
    assert all(m["source"] == "wire" and m.get("span") is None for m in result.models)
    assert {m["id"] for m in result.delivery.metadata["unassigned_native_models"]} == {m["id"] for m in native}


def test_delivery_uses_client_message_and_preserves_native_evidence_and_input():
    native = _native("span", reply("", call()))
    result = _overlay([native], {"a": reply("delivered", call())})
    model, = result.models
    assert model["id"] == model["span"] == result.delivery.timeline[-1] == "span"
    assert model["input"] == native["input"] and model["delivery"]["native_message"] == ""
    assert model["delivery_input"] == {} and model["delivery_input"] != model["input"]
    assert model["output"]["text"] == "delivered" and model["native_output"]["text"] == ""
    assert {r["file"] for r in model["evidence"]} == {
        "logs/network.jsonl", "logs/client_responses/a.json", "otel/spans.jsonl"}


def test_duplicate_receipt_invalidates_delivery():
    p = TraceBuffer("run", "agent", require_client=True)
    p.turn(1, "hello")
    p.event(event("llm_request", payload={}))
    for value in ("first", "second"):
        p.event(event("client_response", complete=True, client_payload=reply(value)))
    doc, root = snapshot(p)
    assert len(doc["steps"]) == 1
    assert any(i["code"] == "duplicate_response" for i in root["issues"])


@pytest.mark.parametrize("failure", [
    {"client_closed_early": True}, {"complete": False}, {"gap": "storage_failed"},
    {"client_payload": {"events": [{"type": "response.output_text.delta", "output_index": 0, "delta": "partial"},
                                   {"type": "response.completed", "response": {"status": "incomplete"}}]}},
])
def test_broken_delivery_is_no_step_and_the_complete_wire_message_is_kept_apart(failure):
    p = TraceBuffer("run", "agent", require_client=True)
    p.turn(1, "hello")
    p.event(event("llm_request", payload={}))
    p.event(event("llm_response", payload=reply("wire message", call())))
    p.event(event("client_response", **{"complete": True, "client_payload": reply("partial", call()), **failure}))
    doc, root = snapshot(p)
    assert [s["source"] for s in doc["steps"]] == ["user"]
    assert root["pending_requests"][0]["status"] == "incomplete"
    held, = root["unconfirmed_replies"]
    assert held["message"] == "wire message" and held["reason"] == "incomplete_client_response"
    assert held["tool_calls"][0]["name"] == "lookup"
    assert "partial" not in json.dumps(doc)


def test_stored_document_detaches_retained_fields_without_copying_discarded_streams():
    from agentbench.trajectory.atif.slim import slim

    class RawEvents(list):
        def __deepcopy__(self, memo):
            raise AssertionError("Dropped native events must not be cloned")

    original = {"extra": {"abb": {"native_events": RawEvents(), "tool_sets": {"t": [{"name": "read"}]}}},
                "steps": [{"message": "old", "extra": {"abb": {"record_ids": ["obsolete"]}}}]}
    stored = slim(original)
    assert "extra" not in stored["steps"][0]
    assert "native_events" not in stored["extra"]["abb"]
    stored["extra"]["abb"]["tool_sets"]["t"][0]["name"] = "changed"
    stored["steps"][0]["message"] = "new"
    assert original["extra"]["abb"]["tool_sets"]["t"][0]["name"] == "read"
    assert original["steps"] == [{"message": "old", "extra": {"abb": {"record_ids": ["obsolete"]}}}]
