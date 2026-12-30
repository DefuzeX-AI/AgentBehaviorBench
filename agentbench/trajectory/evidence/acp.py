"""Extract ACP session events, tool executions and delivered text."""
from collections import defaultdict

from ..atif import BUILDER_VERSION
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


def acp_result_since(events):
    """Earliest eligible result time, distinct from the first tool notification.

    A pending tool can already appear in an approval model's input. Its
    execution starts at the first in-progress update. If that update is
    omitted, require a terminal update before trusting a result. Keep the
    original first-event clock for ordering and for tools without a wait.
    """
    since = events[0].get("timestamp")
    waiting = False
    for event in events:
        status = event["data"]["update"].get("status")
        if status == "pending":
            waiting, since = True, None
        elif waiting and (status == "in_progress" or status in _TERMINAL):
            waiting, since = False, event.get("timestamp")
    return since


def _through_terminal(events):
    """A trailing progress notification cannot reopen a completed call.

    Keep every evidence pointer. Only discard the progress fields when the
    same invocation has a single terminal result and no new execution card.
    """
    updates = [e["data"]["update"] for e in events]
    ends = [i for i, u in enumerate(updates) if u.get("status") in _TERMINAL]
    if len(ends) != 1 or ends[0] == len(events) - 1:
        return events
    end = ends[0]
    if not (updates[end].get("content") or updates[end].get("rawOutput") is not None):
        return events
    for e, u in zip(events[end + 1:], updates[end + 1:]):
        if (u.get("sessionUpdate") != "tool_call_update" or u.get("status") != "in_progress"
                or u.get("rawInput") is not None or u.get("rawOutput") is not None
                or any(e["data"].get(k) != events[end]["data"].get(k) for k in ("invocation_id", "input_id"))):
            return events
    return events[:end + 1]


def acp_tool(session, call_id, events, *, version=BUILDER_VERSION):
    """A tool execution as the Agent reported it over ACP."""
    lifecycle = _through_terminal(events) if version >= 32 else events
    reported = {}
    for event in lifecycle:
        reported.update({key: value for key, value in event["data"]["update"].items() if value is not None})
    first, last = lifecycle[0], lifecycle[-1]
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


def reply_segments(native, *, include_whitespace=False, with_chunks=False):
    """Text each session sent over ACP, cut where a tool call or a prompt boundary interrupts it."""
    segments, current = [], {}
    prompt = None
    for event in native:
        name, data = event.get("event"), event.get("data") or {}
        if name in ("prompt_started", "prompt_completed", "failure"):
            prompt = event if name == "prompt_started" else None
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
            current[session] = {"session": session, "parts": [], "evidence": [], "clock": clock(event.get("timestamp")),
                                "scope": {key: data.get(key) for key in ("input_id", "invocation_id")}}
            if with_chunks:
                current[session].update(prompt=prompt, chunks=[])
            segments.append(current[session])
        if with_chunks:
            current[session]["chunks"].append(event)
        current[session]["parts"].append(content["text"])
        current[session]["evidence"].extend(event["evidence"])
    for segment in segments:
        segment["text"] = "".join(segment.pop("parts"))
    return segments if include_whitespace else [segment for segment in segments if segment["text"].strip()]
