"""Corroborate independently assigned ACP IDs for synchronous bridges.

A timestamp only bounds the search. Within a prompt and request, require the
bridge's exact projection of a model call and a terminal ACP report. Ambiguous
matches are rejected in both directions by the shared association layer.
"""
from collections import defaultdict
import json
import re

from agentbench.observe.tool_links import compatible
from .approvals import dirac, hermes, hermes_history
from ..evidence.clock import clock
from ..evidence.network import history_matches


def same(a, b):
    # Python equality alone equates true and 1.
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def history_receipt(span, call, network):
    # An approval-pending placeholder can also end a span with is_error=false.
    # Require the matching assistant call and a consistent terminal body.
    found = None
    for wire in network:
        messages = wire["input"].get("messages") or []
        for i, msg in enumerate(messages):
            if not isinstance(msg, dict) or msg.get("role") != "tool" or msg.get("tool_call_id") != call["id"]:
                continue
            value = msg.get("content")
            requested = clock(wire["timestamp"])
            if (not value or "approval-pending" in json.dumps(value).lower()
                    or wire["raw_request"].get("truncated") or not compatible(span, wire)
                    or not requested or requested["unix_nano"] < int(span["end_time_unix_nano"])
                    or not history_matches(messages, i, call)
                    or (found and not same(found["value"], value))):
                return None
            if not found:
                found = {"value": value, "ref": wire["evidence"][0]}
    return found


def opencrabs(name, args, update, history):
    # src/acp/turn.rs: tool_call_frame
    return update.get("title") == name and same(args, update.get("rawInput"))


def codewhale(name, args, update, history):
    # crates/tui/src/acp_server.rs: tool_call_title
    detail = next((args[k] for k in ("path", "command", "pattern", "task_id") if k in args), None)
    title = f"{name}: {detail}" if isinstance(detail, str) else name
    return update.get("title") == title and same(args, update.get("rawInput"))


def stakpak(name, args, update, history):
    # cli/src/commands/acp/server.rs: generate_tool_title and create_raw_input
    labels = {"stakpak__view": "Read", "stakpak__run_command": "Run command",
              "stakpak__create": "Creating", "stakpak__str_replace": "Editing"}
    if name not in labels or args.keys() & {"new_string", "old_string", "abs_path"}:
        return False
    key = "command" if name == "stakpak__run_command" else "path"
    if not isinstance(args.get(key), str) or update.get("title") != f"{labels[name]} {args[key]}":
        return False
    renamed = {"old_str": "old_string", "new_str": "new_string"}
    raw = {renamed.get(k, k): v for k, v in args.items()}
    raw["abs_path"] = args.get("path", "unknown")
    return same(raw, update.get("rawInput"))


def fast_agent(name, args, update, history):
    # src/fast_agent/acp/{tool_progress,filesystem_runtime}.py
    if update.get("title") != name:
        return False
    if name == "execute":
        return same(update.get("rawInput"), args)
    if name == "write_text_file" and history and set(args) == {"path", "content"}:
        diffs = [part for part in update.get("content") or [] if isinstance(part, dict) and part.get("type") == "diff"]
        return (len(diffs) == 1 and diffs[0].get("path") == args["path"]
                and diffs[0].get("newText") == args["content"])
    return False


def mistral_vibe(name, args, update, history):
    # vibe/acp/session_updates.py and app_server/_unified_tool_projection.py
    meta = update.get("_meta")
    actual = meta.get("tool_name") if isinstance(meta, dict) else None
    if actual != ("vibe.todo" if name == "todo" else name):
        return False
    if name == "todo" and isinstance(args.get("todos"), list):
        if not all(isinstance(t, dict) for t in args["todos"]):
            return False
        projected = {**args, "todos": [{"status": "pending", "priority": "medium", **t} for t in args["todos"]]}
    elif name == "read_file" and set(args) == {"path", "limit"}:
        projected = {"filePath": args["path"], "offset": None, "limit": args["limit"]}
    elif name == "write_file" and set(args) == {"path", "content"}:
        projected = {"filePath": args["path"], "content": args["content"]}
    elif name == "edit" and set(args) == {"file_path", "old_string", "new_string"}:
        projected = {"filePath": args["file_path"], "changes": [
            {"oldString": args["old_string"], "newString": args["new_string"], "replaceAll": False}]}
    elif name == "bash" and "command" in args and set(args) <= {"command", "timeout_seconds"}:
        # The display projection omits the timeout. Require the full call in history.
        if "timeout_seconds" in args and not history:
            return False
        projected = {"command": args["command"]}
    else:
        return False
    return same(projected, update.get("rawInput"))


PROJECTIONS = {
    "hermes-agent": hermes,
    "dirac": dirac,
    "opencrabs": opencrabs,
    "codewhale": codewhale,
    "stakpak": stakpak,
    "fast-agent": fast_agent,
    "mistral-vibe": mistral_vibe,
}


def _time(record):
    return (clock(record.get("timestamp")) or {}).get("unix_nano")


def _scope(event):
    data = event["data"]
    return data.get("input_id"), data.get("invocation_id")


def _report(events, project):
    updates = [e["data"]["update"] for e in events]
    if (updates[0].get("sessionUpdate") != "tool_call"
            or any(u.get("sessionUpdate") != "tool_call_update" for u in updates[1:])
            or updates[-1].get("status") not in ("completed", "failed")
            or any(u.get("status") in ("completed", "failed") for u in updates[:-1])):
        return None
    if project is dirac:
        return {**updates[-1], "start": updates[0]}
    merged = {}
    for update in updates:
        for key, value in update.items():
            if value is None:
                continue
            if (project is fast_agent and key == "title" and merged.get(key) == "write_text_file"
                    and isinstance(value, str) and re.fullmatch(r"write_text_file \(streaming: [0-9]+\)", value)):
                continue
            if key in ("rawInput", "title", "_meta") and key in merged and not same(merged[key], value):
                return None
            merged[key] = value
    if merged.get("rawOutput") is None and not merged.get("content"):
        return None
    if project is hermes:
        if not updates[-1].get("content"):
            return None
        merged["start"] = updates[0]
    return merged


def _history(following, call, project):
    """True for corroboration, False for no witness, None for a contradiction."""
    if not following or following["raw_request"].get("truncated"):
        return False
    if project is hermes:
        return hermes_history(following["raw_request"], call)
    messages = following["input"].get("messages") or []
    results = [i for i, m in enumerate(messages) if isinstance(m, dict) and m.get("role") == "tool"
               and m.get("tool_call_id") == call["id"]]
    if not results:
        return False
    return True if len(results) == 1 and history_matches(messages, results[0], call) else None


def _emissions(model):
    return (model.get("client_output") or model["output"]).get("tool_calls") or []


def _ordered(window):
    """Background requests without calls cannot claim a tool receipt."""
    emitters = [m for m in window if _emissions(m)]
    for earlier, later in zip(emitters, emitters[1:]):
        end = (clock(earlier.get("ended_at")) or {}).get("unix_nano")
        if (_time(earlier) >= _time(later) or (end is not None and end >= _time(later))
                or (end is None and not earlier.get("terminal_failure"))):
            return False
    return True


def _approval(permissions, start, end, session, update, project):
    # Dirac reports a permission before starting its execution card. The
    # approved command must agree with both the original call and this card.
    delayed = project is dirac and update["start"].get("kind") == "execute"
    matches = []
    for event in permissions:
        data = event["data"]
        card = data.get("tool_call") or {}
        when = _time(event)
        if (not isinstance(card, dict) or not card.get("toolCallId")
                or data.get("session_id") != session or not when or when > end
                or (when > start if delayed else when < start)):
            continue
        if delayed and card.get("rawInput") != {"commands": [update["start"].get("rawInput")]}:
            continue
        matches.append(event)
    if len(matches) == 1:
        event = matches[0]
        data = event["data"]
        if (data.get("outcome") == {"optionId": "allow_once", "outcome": "selected"}
                and data["tool_call"].get("toolCallId") != update["toolCallId"]):
            update["approved"] = data["tool_call"].get("rawInput")
            return event


def prompt_windows(network, native):
    """Index requests by their recorded ACP prompt, never by file or agent order."""
    starts, ends, permissions = defaultdict(list), defaultdict(list), defaultdict(list)
    for event in native:
        if event["event"] == "prompt_started":
            starts[_scope(event)].append(event)
        elif event["event"] == "prompt_completed":
            ends[_scope(event)].append(event)
        elif event["event"] == "permission":
            permissions[_scope(event)].append(event)
    requests = sorted(network, key=lambda m: _time(m) or 0)
    windows = {}
    for scope, rows in starts.items():
        if not all(scope) or len(rows) != 1 or len(ends[scope]) != 1:
            continue
        start, end = _time(rows[0]), _time(ends[scope][0])
        session = rows[0]["data"].get("session_id")
        if not start or not end or not session or ends[scope][0]["data"].get("session_id", session) != session:
            continue
        if any(k != scope and any((_time(e) or 0) <= end for e in starts[k])
               and (not ends[k] or any((_time(e) or end) >= start for e in ends[k])) for k in starts):
            continue
        window = [r for r in requests if _time(r) and start <= _time(r) <= end]
        if _ordered(window):
            windows[scope] = (start, end, session, window)
    return windows, permissions


def receipt_decoder(network, native, project, witnesses):
    windows, permissions = prompt_windows(network, native)

    def candidates(events):
        if not events or _scope(events[0]) not in windows:
            return set()
        scope = _scope(events[0])
        start, end, session, window = windows[scope]
        if any(_scope(e) != scope or e["data"].get("session_id") != session for e in events):
            return set()
        times = [_time(e) for e in events]
        if None in times or times != sorted(times) or not start <= times[0] <= times[-1] <= end:
            return set()
        update = _report(events, project)
        if not update:
            return set()
        anchor = times[0]
        approval = None
        if project in (hermes, dirac):
            approval = _approval(permissions[scope], anchor, times[-1], session, update, project)
            if approval:
                anchor = min(anchor, _time(approval))
        before = [r for r in window if _time(r) < anchor]
        if not before or any(_time(r) == anchor for r in window):
            return set()
        model = before[-1]
        following = window[len(before)] if len(before) < len(window) else None
        if (not compatible(model, {**events[0]["data"], "native_session_id": session})
                or any((model.get(k) or {}).get("truncated") for k in ("raw_request", "raw_response"))
                or not (model["status"] == "complete" or model.get("terminal_failure"))):
            return set()
        output = model.get("client_output") or model["output"]
        if output.get("finish_reason") not in (("completed",) if project is hermes else ("tool_calls", "tool_call")):
            return set()
        # A lossy projection that describes two calls is ambiguous even when
        # only one of them appears in the following request's history.
        matches = []
        for call in _emissions(model):
            name, args = call.get("name"), call.get("arguments")
            if name and isinstance(args, dict) and args and project(name, args, update, True):
                matches.append(call)
        if len(matches) != 1 or not isinstance(matches[0].get("id"), str) or not matches[0]["id"]:
            return set()
        call = matches[0]
        confirmed = _history(following, call, project)
        if confirmed is None or (not confirmed and not project(call["name"], call["arguments"], update, False)):
            return set()
        if following and times[-1] >= _time(following) and not confirmed:
            return set()
        refs = list(approval.get("evidence", [])) if approval else []
        if confirmed:
            if not compatible(following, {**events[0]["data"], "native_session_id": session}):
                return set()
            refs.extend(following.get("evidence", [])[:1])
        witnesses[session, update["toolCallId"]] = refs
        return {call["id"]}

    return candidates
