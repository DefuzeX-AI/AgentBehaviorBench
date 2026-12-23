"""Read framed application reports from ACP's arbitrary stderr chunks."""
from collections import Counter, defaultdict
import json

from agentbench.observe.tool_links import compatible
from ..content import model_output
from ..evidence.acp import reply_segments
from ..evidence.clock import clock
from .native_acp import bind, same_reply
from .receipts import _scope, prompt_windows


def records(native, prefix):
    """Keep all original lines, including messages spanning multiple pipe reads."""
    chunks = defaultdict(list)
    for event in native:
        if event["event"] != "stderr":
            continue
        data = event["data"]
        scope = data.get("input_id"), data.get("invocation_id")
        text = data.get("text")
        if not all(isinstance(key, str) and key for key in scope) or not isinstance(text, str):
            continue
        for line in text.splitlines(keepends=True):
            chunks[scope].append((line, event))
            if not line.endswith("\n"):
                continue
            parts = chunks.pop(scope)
            raw = "".join(part for part, _ in parts)
            if not raw.startswith(prefix):
                continue
            try:
                value = json.loads(raw[len(prefix):])
            except ValueError:
                continue
            if isinstance(value, dict):
                yield value, [ref for _, row in parts for ref in row["evidence"]], parts[0][1]


def nested_tools(models, tools, native):
    """DotCraft supplies the enclosing CodeMode ID at the native dispatch boundary."""
    groups = defaultdict(list)
    for row, refs, event in records(native, "[AppServer] ABB_DOTCRAFT_RESULT "):
        if isinstance(row.get("id"), str):
            groups[row["id"]].append((row, refs, event))
    emitted = [c for m in models for c in (m.get("client_output") or m["output"]).get("tool_calls") or []]
    calls = Counter(c.get("id") for c in emitted)
    parents = {c["id"] for c in emitted if c.get("name") == "CodeMode" and c.get("id") and calls[c["id"]] == 1}
    cards = defaultdict(list)
    for tool in tools:
        cards[tool.get("tool_call_id")].append(tool)
    for cid, rows in groups.items():
        if len(rows) != 1 or not cid.startswith("exec-") or cid in calls or len(cards[cid]) != 1:
            continue
        row, refs, event = rows[0]
        pid = row.get("parent")
        if not isinstance(pid, str) or pid not in parents or len(cards[pid]) != 1:
            continue
        child, parent = cards[cid][0], cards[pid][0]
        if (parent.get("tool_name") != "CodeMode" or child.get("tool_name") != row.get("name")
                or not isinstance(row.get("arguments"), dict) or type(row.get("success")) is not bool
                or "result" not in row or "error" not in row
                or child.get("execution_status") != ("succeeded" if row["success"] else "error")
                or child.get("outputs") not in (None, []) or not compatible(child, parent)
                or not compatible(child, event["data"]) or not child.get("native_session_id")
                or child.get("input_id") != event["data"].get("input_id")
                or child.get("invocation_id") != event["data"].get("invocation_id")
                or parent.get("execution_status") not in ("succeeded", "error")
                or not all(t.get("started_at") and t.get("ended_at") for t in (parent, child))
                or not parent["started_at"] <= child["started_at"] <= child["ended_at"] <= parent["ended_at"]
                or any(not child.get(k) or child[k] != parent.get(k) for k in
                       ("input_id", "invocation_id", "native_session_id"))):
            continue
        child.update(parent_tool_call_id=pid, nested_arguments=row["arguments"],
                     input_arguments=row["arguments"], outputs={"value": row["result"], "error": row["error"]},
                     tool_id_protocol="dotcraft_code_mode", output_source="code_mode_dispatch")
        child["evidence"].extend(refs)


def _aster(native):
    for row, refs, event in records(native, "ABB_ASTER_MESSAGE "):
        if (not row.get("session") or not clock(row.get("ts"))
                or not isinstance(row.get("tool_calls") or [], list)):
            continue
        reply = model_output({"choices": [{"message": row}]})
        yield "aster_transcript", reply, refs, row["ts"], _scope(event), row["session"]
    # Final replies and the background title have distinct ACP channels.
    for segment in reply_segments(native, include_whitespace=True):
        scope = segment["scope"]
        yield ("acp_reply", {"text": segment["text"]}, segment["evidence"], None,
               (scope["input_id"], scope["invocation_id"]), segment["session"])
    for event in native:
        update = event["data"].get("update") or {}
        if (event["event"] == "session_update" and isinstance(update, dict)
                and update.get("sessionUpdate") == "session_info_update" and isinstance(update.get("title"), str)):
            yield ("acp_title", {"text": update["title"]}, event["evidence"], event["timestamp"],
                   _scope(event), event["data"].get("session_id"))


def bind_session(agent, source, spans, native):
    """Bind a native request span only with independent evidence of the same reply."""
    aster = agent == "aster"
    scope, operation = ("aster", "model_request") if aster else ("opencode", "LLM.run")
    requests = [s for s in spans if s["scope"].get("name") == scope and s["name"] == operation
                and s["kind"] == "span" and s["origin"] == "agent_native"]
    source.native_requests = len(requests)
    if aster:
        reports = list(_aster(native))
    else:
        reports = [("kilo_session_step", row, refs, event["timestamp"], _scope(event), row["session"])
                   for row, refs, event in records(native, "ABB_KILO_STEP ")
                   if row.get("step") and row.get("session") and row.get("message")
                   and isinstance(row.get("text"), str) and isinstance(row.get("tool_calls"), list)]
    if not reports:
        return
    windows, _ = prompt_windows(source.network, native)
    sessions = {window[2] for window in windows.values()}
    by_id = {(s["trace_id"], s["span_id"]): s for s in spans}
    options = []
    for wire in source.network:
        when = (clock(wire.get("timestamp")) or {}).get("unix_nano")
        if not when or wire["status"] != "complete" or wire.get("identity_conflicts"):
            continue
        streaming = (wire["raw_request"].get("payload") or {}).get("stream") is True
        for span in requests:
            attrs = span["attributes"]
            if span["status"].get("code") == 2 or not compatible(wire, span):
                continue
            if aster:
                op = "streaming tool chat request" if streaming else "chat request"
                if attrs.get("op") != op or attrs.get("model") != wire["input"].get("model") or str(attrs.get("status")) != "200":
                    continue
                window = span
            else:
                # Kilo's LLM.run returns before the stream is consumed. The
                # containing processor attempt is live for the entire exchange.
                window = by_id.get((span["trace_id"], span.get("parent_span_id")))
                if not window or window["name"] != "SessionProcessor.incompleteAttempt":
                    continue
            start, end = window.get("start_time_unix_nano"), window.get("end_time_unix_nano")
            if not start or not end or not int(start) <= when <= int(end):
                continue
            for index, (kind, output, refs, timestamp, invocation, session) in enumerate(reports):
                if aster and (kind == "acp_title") == streaming:
                    continue
                if invocation not in windows or windows[invocation][2] != session:
                    continue
                if kind == "acp_title":
                    # Aster names the conversation asynchronously between prompts.
                    messages = wire["input"].get("messages") or []
                    if (len(sessions) != 1 or not messages or messages[0].get("role") != "system"
                            or not str(messages[0].get("content")).startswith("Name the conversation below.")):
                        continue
                elif not any(w is wire for w in windows[invocation][3]):
                    continue
                if timestamp and (clock(timestamp) or {}).get("unix_nano", 0) < when:
                    continue
                if same_reply(output, wire):
                    options.append((wire, span, index))
    # Prefer the actual transcript over a redundant final-text echo.
    transcripts = {w["id"] for w, s, i in options if reports[i][0] == "aster_transcript"}
    options = [(w, s, i) for w, s, i in options if w["id"] not in transcripts or reports[i][0] != "acp_reply"]
    wires = Counter(w["id"] for w, s, i in options)
    operations = Counter((s["trace_id"], s["span_id"]) for w, s, i in options)
    matches = Counter(i for w, s, i in options)
    for wire, span, i in options:
        if wires[wire["id"]] != 1 or operations[span["trace_id"], span["span_id"]] != 1 or matches[i] != 1:
            continue
        kind, output, refs, *_ = reports[i]
        call = "reply_with_tool" if output.get("text") else "tool_call"
        bind(span, wire, call if output.get("tool_calls") else "reply_text")
        wire["evidence"].extend(refs)
        wire["reply_evidence"] = {"kind": kind, "span_content": "request_metadata_only",
                                  "pointers": [{"file": r["file"], "line": r["line"]} for r in refs]}
