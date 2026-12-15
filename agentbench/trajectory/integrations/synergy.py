"""Corroborate interrupted AI SDK requests without claiming any native reply."""
from collections import Counter

from agentbench.observe.tool_links import compatible
from ..evidence.clock import clock
from . import decode_json
from .receipts import same


def _message(message):
    """Project the OpenAI-compatible request back to AI SDK message parts."""
    if not isinstance(message, dict):
        return None
    role, text = message.get("role"), message.get("content")
    if role == "tool" and message.get("tool_call_id") and isinstance(text, str):
        return {"role": role, "parts": [{"type": "tool_call_response",
                                         "id": message["tool_call_id"], "response": text}]}
    calls = message.get("tool_calls", [])
    if role not in ("user", "system", "assistant") or not isinstance(calls, list):
        return None
    if calls and role == "assistant" and text is None:
        text = ""
    if not isinstance(text, str):
        return None
    parts = [{"type": "text", "content": text}]
    for call in calls:
        fn = call.get("function") if isinstance(call, dict) else None
        if not isinstance(fn, dict) or not call.get("id") or not fn.get("name") or "arguments" not in fn:
            return None
        parts.append({"type": "tool_call", "id": call["id"], "name": fn["name"],
                      "arguments": decode_json(fn["arguments"])})
    return {"role": role, "parts": parts}


def _matches(attrs, payload):
    messages = payload.get("messages")
    if (not isinstance(messages, list) or not messages or not payload.get("model")
            or attrs.get("gen_ai.request.model") != payload["model"]
            or str(attrs.get("gen_ai.request.max_tokens")) != str(payload.get("max_tokens"))):
        return False
    projected = [_message(m) for m in messages]
    if None in projected or not same(projected, decode_json(attrs.get("gen_ai.input.messages"))):
        return False
    definitions = decode_json(attrs.get("gen_ai.tool.definitions", []))
    if not isinstance(definitions, list):
        return False
    tools = []
    for tool in definitions:
        if (not isinstance(tool, dict) or tool.get("type") != "function"
                or not tool.get("name") or "inputSchema" not in tool):
            return False
        tools.append({"type": "function", "function": {"name": tool["name"],
                      "description": tool.get("description"), "parameters": tool["inputSchema"]}})
    return same(tools, payload.get("tools", []))


def _later_tool_calls(network, items):
    """Find an emitted call repeated in a later AI SDK prompt, independently of its text."""
    from ..evidence.otel import emitted_ids

    chats = [s for s in items if s["scope"].get("name") == "gen_ai"
             and s["attributes"].get("gen_ai.operation.name") == "chat"]
    recorded = {cid for s in chats for cid in emitted_ids(s)}
    candidates = {}
    counts = Counter()
    for wire in network:
        calls = (wire.get("client_output") or wire["output"]).get("tool_calls") or []
        counts.update(c["id"] for c in calls if isinstance(c.get("id"), str))
        if len(calls) != 1 or wire["status"] != "complete" or wire["raw_response"].get("truncated"):
            continue
        call = calls[0]
        cid = call.get("id")
        end = clock(wire.get("ended_at"))
        if (end and isinstance(cid, str) and cid and cid not in recorded and call.get("name")
                and isinstance(call.get("arguments"), dict)):
            candidates[cid] = (wire, end["unix_nano"], call)
    for span in chats:
        if not candidates:
            break
        messages = decode_json(span["attributes"].get("gen_ai.input.messages"))
        if not isinstance(messages, list) or not span.get("start_time_unix_nano"):
            continue
        for index, msg in enumerate(messages):
            if not isinstance(msg, dict) or msg.get("role") != "assistant" or not isinstance(msg.get("parts"), list):
                continue
            calls = [p for p in msg["parts"] if isinstance(p, dict) and p.get("type") == "tool_call"]
            if len(calls) != 1 or not isinstance(cid := calls[0].get("id"), str) or cid not in candidates:
                continue
            wire, end, call = candidates[cid]
            if (counts[cid] == 1 and int(span["start_time_unix_nano"]) > end and compatible(span, wire)
                    and same(calls[0], {"type": "tool_call", **call})):
                wire["reply_evidence"] = {"kind": "tool_call_in_later_input", "message_index": index,
                                          "pointer": {"file": span["ref"]["file"], "line": span["ref"]["line"]}}
                del candidates[cid]


def prepare(source, items):
    from .native_acp import bind

    _later_tool_calls(source.network, items)
    failed = [(w, clock(w["timestamp"])) for w in source.network
              if w.get("terminal_failure") and not w["raw_request"].get("truncated")
              and isinstance(w["raw_request"].get("payload"), dict)]
    pairs = []
    for span in items:
        attrs = span["attributes"]
        start, end = span.get("start_time_unix_nano"), span.get("end_time_unix_nano")
        if (not start or not end or span["scope"].get("name") != "gen_ai"
                or attrs.get("gen_ai.operation.name") != "chat" or "gen_ai.output.messages" in attrs
                or attrs.get("gen_ai.response.id")):
            continue
        for wire, when in failed:
            if (when and int(start) <= when["unix_nano"] <= int(end) and compatible(span, wire)
                    and _matches(attrs, wire["raw_request"]["payload"])):
                pairs.append((span, wire))
    spans = Counter((s["trace_id"], s["span_id"]) for s, _ in pairs)
    wires = Counter(w["id"] for _, w in pairs)
    for span, wire in pairs:
        if spans[span["trace_id"], span["span_id"]] == wires[wire["id"]] == 1:
            bind(span, wire, "request_only")
