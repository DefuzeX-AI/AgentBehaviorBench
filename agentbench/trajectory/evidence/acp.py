"""Extract ACP session events, tool executions and delivered text."""
from collections import defaultdict

from ..atif.contracts import stable_id
from . import ACP
from .clock import clock

_TERMINAL = {"completed": "succeeded", "failed": "error"}


def acp_tool_reports(native, *, split_invocations=False):
    """Some clients restart their call counter on each prompt."""
    reports = defaultdict(list)
    for event in native:
        data = event.get("data") or {}
        update = data.get("update")
        if (event.get("event") == "session_update" and isinstance(update, dict)
                and update.get("sessionUpdate") in ("tool_call", "tool_call_update")
                and isinstance(update.get("toolCallId"), str) and update["toolCallId"]):
            key = (data.get("session_id"), update["toolCallId"])
            if split_invocations:
                key += (data.get("input_id"), data.get("invocation_id"))
            reports[key].append(event)
    return reports


def acp_tool(session, call_id, events):
    """A tool execution as the Agent reported it over ACP."""
    reported = {}
    for event in events:
        reported.update({key: value for key, value in event["data"]["update"].items() if value is not None})
    first, last = events[0], events[-1]
    data = first["data"]
    refs = [ref for event in events for ref in event.get("evidence", [])]
    return {"run_id": None, "case_id": data.get("case_id"), "attempt_id": data.get("attempt_id"),
            "input_id": data.get("input_id"), "invocation_id": data.get("invocation_id"),
            "native_session_id": session, "identity_conflicts": None,
            "id": stable_id("acp_tool", refs[0]["file"] if refs else None, session, call_id),
            "kind": "tool", "source": ACP, "span": None, "tool_call_id": call_id,
            # ACP names a tool by its display title; nothing is parsed out of it.
            "tool_name": reported.get("title") or reported.get("kind") or "unknown",
            "input_arguments": reported.get("rawInput"),
            "outputs": reported["rawOutput"] if "rawOutput" in reported else reported.get("content"),
            "execution_status": _TERMINAL.get(reported.get("status"), "not_observed"),
            "timestamp": first.get("timestamp"), "started_at": first.get("timestamp"),
            "ended_at": last.get("timestamp") if reported.get("status") in _TERMINAL else None,
            "evidence": list(refs), "session_evidence": list(refs),
            "sources": [ACP], "clock": clock(first.get("timestamp"))}


def reply_segments(native, *, include_whitespace=False):
    """Text each session sent over ACP, cut where a tool call or a prompt boundary interrupts it."""
    segments, current = [], {}
    for event in native:
        name, data = event.get("event"), event.get("data") or {}
        if name in ("prompt_started", "prompt_completed", "failure"):
            current.clear()
            continue
        if name != "session_update" or not event.get("evidence"):
            continue
        session, update = data.get("session_id"), data.get("update") or {}
        kind = update.get("sessionUpdate")
        if kind in ("tool_call", "tool_call_update"):
            current.pop(session, None)
            continue
        content = update.get("content") or {}
        if kind != "agent_message_chunk" or content.get("type") != "text" or not isinstance(content.get("text"), str):
            continue
        if session not in current:
            current[session] = {"session": session, "text": "", "evidence": [], "clock": clock(event.get("timestamp")),
                                "scope": {key: data.get(key) for key in ("input_id", "invocation_id")}}
            segments.append(current[session])
        current[session]["text"] += content["text"]
        current[session]["evidence"].extend(event["evidence"])
    return segments if include_whitespace else [segment for segment in segments if segment["text"].strip()]
