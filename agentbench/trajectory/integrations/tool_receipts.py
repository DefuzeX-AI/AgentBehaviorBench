"""Decode execution reports outside ACP tool cards, scoped to one synchronous prompt.

The report, emitted call and next request's tool result must all agree. Neither
a log line nor an echoed model history can create an execution by itself.
"""
from collections import Counter, defaultdict
import json
import re

from agentbench.observe.tool_links import compatible
from ..atif.contracts import stable_id
from ..evidence import ACP, NETWORK
from ..evidence.clock import clock
from ..evidence.network import finished_tool_stream, history_matches
from .receipts import _emissions, _scope, _time, prompt_windows, same


def _object(text):
    try:
        value = json.loads(text)
    except (ValueError, TypeError):
        return None
    return value if isinstance(value, dict) else None


def agentao_plan(events, call, result, until):
    if call["name"] != "todo_write" or set(call["arguments"]) != {"todos"}:
        return
    todos = call["arguments"]["todos"]
    if not isinstance(todos, list) or not todos or not all(
        isinstance(t, dict) and set(t) == {"content", "status"} and isinstance(t["content"], str)
        and t["status"] in ("completed", "in_progress", "pending") for t in todos
    ):
        return
    counts = Counter(t["status"] for t in todos)
    expected = (f"Todo list updated: {len(todos)} task(s) ({counts['completed']} completed, "
                f"{counts['in_progress']} in progress, {counts['pending']} pending)")
    plans = [e for e in events if e["event"] == "session_update" and _time(e) < until
             and isinstance(e["data"].get("update"), dict) and e["data"]["update"].get("sessionUpdate") == "plan"]
    entries = [dict(t, priority="medium") for t in todos]
    if len(plans) == 1 and result == expected and same(entries, plans[0]["data"]["update"].get("entries")):
        return plans, {"reported_at": plans[0]["timestamp"], "ended_at": None}


def panwatch_sse(events, call, result, until):
    reports = []
    for event in events:
        if event["event"] != "stderr" or not isinstance(event["data"].get("text"), str):
            continue
        for block in event["data"].get("text", "").split("\n\n"):
            match = re.fullmatch(r"id: (\d+)\nevent: (tool_call_start|tool_result)\ndata: (.+)", block.strip())
            if match:
                body = _object(match[3])
                if body and body.get("call_id") == call["id"]:
                    reports.append((int(match[1]), match[2], body, event))
    if [r[1] for r in reports] != ["tool_call_start", "tool_result"]:
        return
    (i, _, start, first), (j, _, end, last) = reports
    data = _object(result)
    when = (clock(end.get("observed_at")) or {}).get("unix_nano")
    if (i >= j or not data or not when or not _time(first) <= when < until or _time(first) > _time(last)
            or any(r.get("tool") != call["name"] or r.get("name") != call["name"] for r in (start, end))
            or not same(start.get("arguments"), call["arguments"]) or end.get("ok") is not True
            or not end.get("summary") or end.get("error_code") is not None
            or any(not same(end.get(k), data.get(k)) for k in ("summary", "ok", "error_code", "sources"))
            or (clock(data.get("observed_at")) or {}).get("unix_nano") != when):
        return
    # stderr can be flushed after the next request. Use the tool's own clock.
    return [first, last], {"ended_at": end["observed_at"], "reported_duration_ms": end.get("duration_ms")}


_LOG = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} - +(INFO|WARNING) - \[default\] (.*)$")


def _webqa_declared(wire, name):
    """Use this request's inventory. Older recordings may have no inventory."""
    if not isinstance(name, str) or not name:
        return False
    tools = wire["input"].get("tools")
    if tools is None:
        return True
    return isinstance(tools, list) and any(
        isinstance(tool, dict) and isinstance(tool.get("function"), dict)
        and tool["function"].get("name") == name for tool in tools)


def _webqa_arguments(call, preview, legacy):
    if not legacy and preview.endswith("…"):
        # flash/runner.py logs the first 200 characters of sorted JSON. The
        # receiving request must still contain the entire original call.
        full = json.dumps(call["arguments"], ensure_ascii=False, sort_keys=True)
        return len(full) > 200 and preview == full[:200] + "…"
    return same(_object(preview), call["arguments"])


def _webqa_compacted(cid, previous, value):
    """Recognize only the runner's transformations of an already matched result."""
    if not isinstance(previous, str) or not isinstance(value, str):
        return False
    if value == previous or value == f"[snapshot removed to save context, was ~{len(previous)} chars]":
        return True
    if value.startswith(previous + "\n[screenshot image removed after consumption,"):
        images = re.findall(r"\[image: ([^,]+), (\d+) base64 chars — not inlined\]", previous)
        fields = [f"image_{i}_media_type={mime} image_{i}_base64_chars={size}"
                  for i, (mime, size) in enumerate(images, 1)]
        marker = ", ".join(["screenshot image removed after consumption", f"tool_use_id={cid}", *fields])
        return bool(images) and value == previous + "\n[" + marker + "]"
    return value == re.sub(r"(?:\n|^)##\s*Latest page snapshot\n.*",
                           "\n[inline snapshot removed to save context]", previous, flags=re.DOTALL)


def webqa_browser(events, call, result, until, *, wire, legacy=False):
    name = call["name"]
    if not isinstance(result, str) or not result:
        return
    if not legacy and (not _webqa_declared(wire, name) or result.lstrip().startswith(
            ("[snapshot removed to save context,", "[inline snapshot removed to save context]"))):
        return
    prefix, success, error = f"tool_call: {name} ", f"tool_result [{name}]: ", f"tool_error [{name}]: "
    reports = []
    for event in events:
        if event["event"] != "stderr" or _time(event) >= until or not isinstance(event["data"].get("text"), str):
            continue
        for line in event["data"].get("text", "").splitlines():
            match = _LOG.fullmatch(re.sub(r"\x1b\[[0-9;]*m", "", line))
            if match and ((match[1] == "INFO" and match[2].startswith((prefix, success)))
                          or (not legacy and match[1] == "WARNING" and match[2].startswith(error))):
                reports.append((match[2], event))
    # WebQA logs calls serially without IDs. Require an unambiguous pair
    # in both the emitted batch and the log, even for repeated tool names.
    if len(reports) % 2 or (legacy and len(reports) != 2):
        return
    pairs = []
    for (start, first), (end, last) in zip(reports[::2], reports[1::2]):
        if not start.startswith(prefix) or not end.startswith((success, error)) or _time(first) > _time(last):
            return
        preview = start[len(prefix):]
        if _webqa_arguments(call, preview, legacy):
            pairs.append((first, last, preview, end))
    if len(pairs) != 1:
        return
    first, last, preview, end = pairs[0]
    if not legacy and sum(_webqa_arguments(c, preview, False)
                          for c in _emissions(wire) if c.get("name") == name) != 1:
        return
    # runner.py logs previews. Only the next request supplies the complete text.
    extra = {}
    if end.startswith(error) and end == error + result[:200].split("\n", 1)[0]:
        extra["execution_status"] = "error"
    elif end != success + result[:300].replace("\n", " "):
        return
    if name == "mcp__browser__take_screenshot":
        # flash/core/engine.py sets these defaults after logging the model arguments.
        args = {"format": "jpeg", "quality": 55, **call["arguments"]}
        if not same(args, call["arguments"]):
            extra["executed_arguments"] = args
    return [first, last], extra


REPORTS = {"agentao": agentao_plan, "panwatch": panwatch_sse, "webqa-agent": webqa_browser}


def _history(network):
    results = defaultdict(list)
    for wire in network:
        messages = wire["input"].get("messages")
        if not isinstance(messages, list):
            continue
        for pos, message in enumerate(messages):
            if isinstance(message, dict) and message.get("role") == "tool" and isinstance(message.get("tool_call_id"), str):
                results[message["tool_call_id"]].append((wire, messages, pos))
    return results


def _receipt(decoder, events, session, call, wire, following, history, webqa):
    if not history or history[0][0] is not following or sum(r is following for r, _, _ in history) != 1:
        return
    result = history[0][1][history[0][2]].get("content")
    if decoder is webqa_browser:
        matched = decoder(events, call, result, _time(following), wire=wire, legacy=not webqa)
    else:
        matched = decoder(events, call, result, _time(following))
    if not matched:
        return
    reports, extra = matched
    effective = dict(call, arguments=extra.get("executed_arguments", call["arguments"]))
    if (len({r["id"] for r, _, _ in history}) != len(history)
            or wire["evidence"][-1]["line"] >= following["evidence"][0]["line"]):
        return
    previous = result
    for r, messages, pos in history:
        if (r["raw_request"].get("truncated") or not compatible(wire, r)
                or not history_matches(messages, pos, effective, strict=True)):
            return
        value = messages[pos].get("content")
        if not same(value, result) and not (webqa and _webqa_compacted(call["id"], previous, value)):
            return
        previous = value
    first, last = reports[0], reports[-1]
    data = first["data"]
    refs = [ref for e in reports for ref in e["evidence"]]
    if (not refs or (decoder is agentao_plan and data.get("session_id") != session)
            or any(not compatible(wire, e["data"]) for e in reports)):
        return
    failure = wire.get("terminal_failure")
    return {"id": stable_id(decoder.__name__, session, call["id"]), "kind": "tool", "source": ACP,
            "sources": [ACP, NETWORK], "run_id": None, "span": None, "identity_conflicts": None,
            "case_id": data.get("case_id"), "attempt_id": data.get("attempt_id"),
            "input_id": data["input_id"], "invocation_id": data["invocation_id"], "native_session_id": session,
            "tool_call_id": call["id"], "tool_name": call["name"], "input_arguments": call["arguments"],
            "execution_status": "succeeded", "outputs": result, "output_source": "model_request_tool_message",
            "tool_id_protocol": decoder.__name__, "timestamp": first["timestamp"], "clock": clock(first["timestamp"]),
            "started_at": first["timestamp"] if len(reports) > 1 else None, "ended_at": last["timestamp"],
            "session_evidence": refs, "evidence": [*refs, following["evidence"][0]],
            **({"wire_terminal_failure": failure} if failure else {}), **extra}


def execution_decoder(agent_id, network, native, *, version, live=False):
    decoder = REPORTS[agent_id]
    webqa = decoder is webqa_browser and version >= 35

    def executions(models, tools):
        windows, _ = prompt_windows(network, native, allow_open=live and webqa)
        history = _history(network)
        existing = {t.get("tool_call_id") for t in tools}
        request_ids = Counter(m.get("call_id") for m in network)
        owners = defaultdict(list)
        for model in models:
            for call in _emissions(model):
                owners[call.get("id")].append((model, call))
        counts = Counter(c.get("id") for m in network for c in _emissions(m))
        found = []
        for scope, (start, end, session, window) in windows.items():
            scoped = [e for e in native if _scope(e) == scope and e["data"].get("session_id", session) == session
                      and e["data"].get("agent_id", agent_id) == agent_id and start <= (_time(e) or 0) <= end]
            for wire, following in zip(window, window[1:]):
                calls = _emissions(wire)
                if (not calls or not wire.get("call_id") or request_ids[wire["call_id"]] != 1
                        or (wire.get("client_output") or wire["output"]).get("finish_reason") != "tool_calls"
                        or (wire["status"] != "complete" and not finished_tool_stream(wire))
                        or any(wire[k].get("truncated") for k in ("raw_request", "raw_response"))):
                    continue
                events = [e for e in scoped if _time(wire) < _time(e)]
                for call in calls:
                    cid = call.get("id")
                    # Preserve reproducible exports when an old builder is explicitly requested.
                    if version < 35 and decoder is webqa_browser and call.get("name") not in (
                            "mcp__browser__new_page", "mcp__browser__take_snapshot", "mcp__browser__take_screenshot"):
                        continue
                    if (not cid or cid in existing or counts[cid] != 1 or len(owners[cid]) != 1
                            or not isinstance(call.get("arguments"), dict)
                            or (not webqa and sum(c.get("name") == call.get("name") for c in calls) > 1)):
                        continue
                    owner, emitted = owners[cid][0]
                    if (owner.get("call_id") != wire["call_id"] or not same(call, emitted)
                            or not compatible(owner, wire) or not compatible(owner, {"native_session_id": session,
                                "input_id": scope[0], "invocation_id": scope[1]})):
                        continue
                    receipt = _receipt(decoder, events, session, call, wire, following, history[cid], webqa)
                    if receipt:
                        found.append(receipt)
        return found

    return executions
