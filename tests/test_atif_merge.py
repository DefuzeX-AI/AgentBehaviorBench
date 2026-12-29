"""One operation recorded by the trace, the wire and ACP becomes one record that names its sources."""
from datetime import datetime, timedelta, timezone

from agentbench.trajectory.association import merge, output_key, pair_models
from agentbench.trajectory.evidence import ACP, NETWORK, TRACE
from agentbench.trajectory.evidence.acp import acp_tool, acp_tool_reports
from agentbench.trajectory.evidence.clock import NETWORK_LEAD, clock

START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def moment(seconds):
    return (START + timedelta(seconds=seconds)).isoformat()


def traced(name, seconds, *, text="", calls=()):
    """A model record read from an exported span."""
    when = clock(moment(seconds))
    return {"id": name, "kind": "model", "source": "agent_native", "call_id": None,
            "output": {"text": text, "tool_calls": [{"id": cid, "name": "read", "arguments": args} for cid, args in calls]},
            "evidence": [{"file": "otel/spans.jsonl", "line": int(seconds * 10) + 1}],
            "agent_otel": [{"start_time": when["start_time"], "unix_nano": str(when["unix_nano"])}]}


def wired(name, seconds, *, text="", calls=()):
    """A model record read from the interceptor's wire record."""
    return {"id": name, "kind": "model", "source": "wire", "call_id": "wire-" + name,
            "output": {"text": text, "tool_calls": [{"id": cid, "name": "read", "arguments": args} for cid, args in calls]},
            "client_output": None, "evidence": [{"file": "logs/network.jsonl", "line": int(seconds * 10) + 1}],
            "sources": [NETWORK], "clock": clock(moment(seconds), NETWORK_LEAD)}


def tool(name, call_id):
    return {"id": name, "kind": "tool", "source": "agent_native", "tool_call_id": call_id,
            "evidence": [{"file": "otel/spans.jsonl", "line": 90}]}


def report(seconds, line, *, session="root-session", **update):
    return {"event": "session_update", "timestamp": moment(seconds),
            "data": {"session_id": session, "input_id": "input-1", "update": update},
            "evidence": [{"file": "steps/0001/acp-events.jsonl", "line": line}]}


def said(seconds, line, text, **kwargs):
    return report(seconds, line, sessionUpdate="agent_message_chunk", content={"type": "text", "text": text}, **kwargs)


def test_the_network_clock_is_moved_back_by_the_measured_lead():
    assert clock(moment(1))["unix_nano"] - clock(moment(1), NETWORK_LEAD)["unix_nano"] == 140_000_000
    assert clock(moment(1), NETWORK_LEAD)["start_time"] == moment(0.86)
    assert clock("not a time") is None and clock("2026-01-01T00:00:00") is None and clock(None) is None


def test_a_model_call_is_identified_by_its_tool_call_ids_or_its_text():
    # The trace redacts arguments; the ids it emitted are still the wire's.
    exported = traced("m1", 1, calls=[("call-1", {"key": "[REDACTED]"})])
    sent = wired("n1", 1.1, calls=[("call-1", {"key": "secret"})])
    assert output_key(exported) == output_key(sent) == ("tool_calls", ("call-1",))
    assert output_key(traced("m2", 2, text=" done\n")) == output_key(wired("n2", 2.1, text="done")) == ("text", "done")
    assert output_key(traced("m3", 3, text="call-1")) != output_key(exported)


def test_equal_outputs_pair_in_recorded_order_and_the_rest_stay_alone():
    trace = [traced("m2", 5, text="ok"), traced("m1", 1, text="ok"), traced("m3", 7, text="only traced")]
    network = [wired("n2", 5.1, text="ok"), wired("n1", 1.1, text="ok"), wired("n3", 9, text="only wired")]
    assert [(a["id"], b["id"]) for a, b in pair_models(trace, network)] == [("m1", "n1"), ("m2", "n2")]


def test_merge_names_the_sources_of_every_record():
    m1, m2 = traced("m1", 1, calls=[("call-1", {})]), traced("m2", 3, text="done")
    exported_tool = tool("t1", "call-1")
    models, tools = [m1, m2], [exported_tool]
    network = [wired("n1", 1.1, calls=[("call-1", {})]), wired("n3", 5, calls=[("call-2", {})])]
    native = [report(1.5, 1, sessionUpdate="tool_call", toolCallId="call-1", title="read: a.txt", rawInput={"path": "a.txt"}),
              report(5.5, 2, sessionUpdate="tool_call", toolCallId="call-2", title="exec: ls", rawInput={"command": "ls"}),
              report(6.0, 3, sessionUpdate="tool_call_update", toolCallId="call-2", status="completed", rawOutput="a.txt"),
              said(7.0, 4, "do"), said(7.1, 5, "ne")]
    merge(models, tools, network, native)
    # The wire call both recorded is folded into the span's record, with the wire's evidence.
    assert [model["id"] for model in models] == ["m1", "m2", "n3"]
    assert m1["sources"] == [NETWORK, TRACE] and m1["call_id"] == "wire-n1"
    assert {ref["file"] for ref in m1["evidence"]} == {"otel/spans.jsonl", "logs/network.jsonl"}
    # Reply text sent over ACP is the text of the model call that produced it.
    assert m2["sources"] == [TRACE, ACP] and m2["native_session_id"] == "root-session"
    assert [ref["line"] for ref in m2["session_evidence"]] == [4, 5]
    assert models[2]["sources"] == [NETWORK] and models[2]["clock"]["start_time"] == moment(4.86)
    # A reported tool call the trace also exported is one execution; one only ACP reported is a record of its own.
    assert exported_tool["sources"] == [TRACE, ACP] and len(exported_tool["evidence"]) == 2
    reported = tools[1]
    assert (reported["sources"], reported["tool_call_id"], reported["tool_name"]) == ([ACP], "call-2", "exec: ls")
    assert (reported["input_arguments"], reported["outputs"], reported["execution_status"]) == ({"command": "ls"}, "a.txt", "succeeded")
    assert reported["native_session_id"] == "root-session" and reported["clock"]["start_time"] == moment(5.5)
    assert (reported["started_at"], reported["ended_at"]) == (moment(5.5), moment(6.0))


def test_an_unfinished_acp_tool_report_is_not_observed_to_end():
    (key, events), = acp_tool_reports([report(1, 1, sessionUpdate="tool_call", toolCallId="call-1", kind="execute",
                                              status="in_progress")]).items()
    reported = acp_tool(*key, events)
    assert (reported["execution_status"], reported["ended_at"], reported["tool_name"]) == ("not_observed", None, "execute")


def test_reply_text_two_model_calls_share_names_no_session():
    # A child may say what the root then repeats: the text alone cannot tell them apart.
    first, second = traced("m1", 1, text="391"), traced("m2", 2, text="391")
    models = [first, second]
    merge(models, [], [], [said(3, 1, "391")])
    assert first["sources"] == [TRACE, ACP] and second["sources"] == [TRACE]
    assert "native_session_id" not in first and "native_session_id" not in second


def test_reply_text_is_cut_at_tool_calls_and_prompt_boundaries():
    before, after = traced("m1", 1, text="looking", calls=[("call-1", {})]), traced("m2", 3, text="found it")
    models = [before, after]
    native = [said(1.2, 1, "looking"), report(1.5, 2, sessionUpdate="tool_call", toolCallId="call-1", title="read"),
              said(3.2, 3, "found "), said(3.3, 4, "it"),
              {"event": "prompt_completed", "timestamp": moment(4), "data": {}, "evidence": []}, said(5, 5, "late notice")]
    merge(models, [], [], native)
    assert before["sources"] == after["sources"] == [TRACE, ACP]
    assert [ref["line"] for ref in after["evidence"] if ref["file"].endswith("acp-events.jsonl")] == [3, 4]


def test_acp_preview_requires_one_verified_history_and_retains_provenance():
    from agentbench.trajectory.association import _recover_reported_results

    emission = wired("a", 1, calls=[("c", {"n": 1})])
    body = [{"type": "content", "content": {"type": "text", "text": "abc"}}]
    for args, text, expected in [('{"n":1}', "abc123", "abc123"), ('{"n":1}', "bcd", body),
                                ('{"n":2}', "abc123", body), ('{"n":true}', "abc123", body)]:
        result = dict(wired("b", 3), timestamp=moment(3))
        emission["input"] = {}
        result["input"] = {"messages": [
            {"role": "assistant", "tool_calls": [{"id": "c", "function": {"name": "read", "arguments": args}}]},
            {"role": "tool", "tool_call_id": "c", "content": text}]}
        receipt = dict(tool("read", "c"), outputs=body, execution_status="succeeded",
                       sources=[ACP], started_at=moment(2), ended_at=moment(4))
        _recover_reported_results([receipt], [emission, result], version=31)
        assert receipt["outputs"] == expected
        assert bool(receipt.get("reported_chars")) == (expected != body)
        assert (NETWORK in receipt["sources"]) == (expected != body)


def test_acp_preview_ignores_pre_execution_messages_but_blocks_conflicting_results():
    from agentbench.trajectory.association import _recover_reported_results

    emission = dict(wired("a", 1, calls=[("c", {"n": 1})]), input={})
    body = [{"type": "content", "content": {"type": "text", "text": "abc"}}]

    def history(name, at, text):
        return dict(wired(name, at), timestamp=moment(at), input={"messages": [
            {"role": "assistant", "tool_calls": [{"id": "c", "function": {"name": "read", "arguments": '{"n":1}'}}]},
            {"role": "tool", "tool_call_id": "c", "content": text}]})

    for at, expected in [(1.5, "abc123"), (5, body)]:
        receipt = dict(tool("read", "c"), outputs=body, execution_status="succeeded",
                       sources=[ACP], started_at=moment(2), ended_at=moment(4))
        records = [emission, history("b", 3, "abc123"), history("c", at, "other")]
        _recover_reported_results([receipt], records, version=31)
        assert receipt["outputs"] == expected


def _preview_lifecycle(*, transitions, requests, version=32, emitter_scope=None):
    emission = dict(wired("a", 1, calls=[("c", {"n": 1})]), input={}, **(emitter_scope or {}))
    wire = [emission]
    for i, (at, value, changes) in enumerate(requests):
        arguments = changes.get("arguments", '{"n":1}')
        past = {"id": "c", "function": {"name": changes.get("name", "read"), "arguments": arguments}}
        wire.append(dict(wired(str(i), at), timestamp=moment(at), input={"messages": [
            {"role": "assistant", "tool_calls": [past]}, {"role": "tool", "tool_call_id": "c", "content": value}]},
            **changes.get("scope", {})))
    updates = []
    for i, (at, status) in enumerate(transitions, 1):
        fields = {}
        if status in ("completed", "failed"):
            fields["content"] = [{"type": "content", "content": {"type": "text", "text": "abc"}}]
        updates.append(report(at, i, sessionUpdate="tool_call" if i == 1 else "tool_call_update",
                              toolCallId="c", status=status, **fields))
    tools = []
    merge([], tools, wire, updates, version=version)
    tool, = tools
    return tool


def test_pending_history_is_excluded_even_when_it_arrives_after_the_first_acp_notification():
    from agentbench.trajectory.atif.slim import tool_execution

    states = [(2, "pending"), (4, "in_progress"), (6, "completed")]
    history = [(3, "arbitrary interim text", {"arguments": '{"n":false}'}), (5, "abc123", {}), (7, "abc123", {})]
    data = _preview_lifecycle(transitions=states, requests=history)
    assert data["outputs"] == "abc123"
    assert (data["started_at"], data["ended_at"]) == (moment(2), moment(6))
    assert data["output_observed_at"] == moment(5)
    assert data["reported_chars"] == 3
    assert [ref["line"] for ref in data["evidence"]] == [1, 2, 3, 51]
    stored = tool_execution("tool_execution", data, {"records": {data["id"]: data["evidence"]}})
    assert stored["output_source"] == "model_request_tool_message"
    assert stored["output_observed_at"] == moment(5)
    legacy = _preview_lifecycle(transitions=states, requests=history, version=31)
    assert legacy["outputs"][0]["content"]["text"] == "abc"
    assert "output_observed_at" not in legacy


def test_result_visibility_requires_both_an_executed_tool_and_a_verified_later_request():
    states = [(2, "pending"), (4, "in_progress"), (6, "completed")]
    requests = [(3, "abc interim", {}), (7, "abc full", {})]
    for until in (1, 2):
        tool = _preview_lifecycle(transitions=states[:until], requests=requests)
        assert tool["execution_status"] == "not_observed" and tool["outputs"] is None
    preview = _preview_lifecycle(transitions=states, requests=requests[:1])
    assert preview["outputs"][0]["content"]["text"] == "abc"
    final = _preview_lifecycle(transitions=states, requests=requests)
    assert final["outputs"] == "abc full"
    assert final["output_observed_at"] == moment(7) and "output_observed_at" not in preview
    # Without a running event, the pending phase ends at the terminal report.
    direct = _preview_lifecycle(transitions=[(2, "pending"), (6, "failed")], requests=requests)
    assert direct["execution_status"] == "error" and direct["outputs"] == "abc full"


def test_pending_state_does_not_relax_result_identity_or_conflict_checks():
    states = [(2, "pending"), (4, "in_progress"), (6, "completed")]
    for value, changes in [("other", {}), ("abc conflict", {}), ("abc full", {"arguments": '{"n":true}'}),
                           ("abc full", {"name": "different"})]:
        tool = _preview_lifecycle(transitions=states, requests=[(7, "abc full", {}), (8, value, changes)])
        assert "output_observed_at" not in tool and NETWORK not in tool["sources"]
    for scope in ({"native_session_id": "other"}, {"ambiguous_tool_ids": ["c"]}, {"identity_conflicts": ["conflict"]}):
        tool = _preview_lifecycle(transitions=states, requests=[(7, "abc full", {})], emitter_scope=scope)
        assert "output_observed_at" not in tool and NETWORK not in tool["sources"]


def test_delayed_progress_cannot_replace_a_terminal_result_or_timestamp():
    for state, outcome in (("completed", "succeeded"), ("failed", "error")):
        updates = [report(1, 1, sessionUpdate="tool_call", toolCallId="c", status="pending"),
                   report(2, 2, sessionUpdate="tool_call_update", toolCallId="c", status="in_progress"),
                   report(3, 3, sessionUpdate="tool_call_update", toolCallId="c", status=state, content="reply"),
                   report(4, 4, sessionUpdate="tool_call_update", toolCallId="c", status="in_progress",
                          content="late output")]
        tools = []
        merge([], tools, [], updates)
        item, = tools
        assert item["execution_status"] == outcome
        assert item["ended_at"] == moment(3) and item["outputs"] == "reply"
        assert [ref["line"] for ref in item["evidence"]] == [1, 2, 3, 4]
        assert acp_tool("s", "c", updates, version=31)["execution_status"] == "not_observed"


def test_reused_call_id_does_not_inherit_an_earlier_completion():
    done = report(1, 1, sessionUpdate="tool_call_update", toolCallId="c", status="completed", content="reply")
    for change in ({"sessionUpdate": "tool_call"}, {"rawInput": {"path": "x"}}, {"status": "pending"}):
        fields = {"sessionUpdate": "tool_call_update", "toolCallId": "c", "status": "in_progress"}
        later = report(2, 2, **{**fields, **change})
        assert acp_tool("s", "c", [done, later])["execution_status"] == "not_observed"
    later = report(2, 2, sessionUpdate="tool_call_update", toolCallId="c", status="in_progress")
    later["data"]["input_id"] = "other"
    assert acp_tool("s", "c", [done, later])["execution_status"] == "not_observed"
