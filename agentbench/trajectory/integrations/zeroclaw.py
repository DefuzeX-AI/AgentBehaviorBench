"""ZeroClaw v0.8.5 exports instantaneous request/response and start/result events."""
from collections import Counter, defaultdict

from agentbench.observe.tool_links import compatible
from ..evidence.clock import clock
from . import decode_json


def _parts(attrs):
    replies = decode_json(attrs.get("gen_ai.output.messages"))
    if not isinstance(replies, list) or len(replies) != 1 or not isinstance(replies[0], dict):
        return
    msg = replies[0]
    if msg.get("role") != "assistant" or not isinstance(msg.get("content"), (str, type(None))):
        return
    parts = []
    if isinstance(msg.get("content"), str) and msg["content"]:
        parts.append({"type": "text", "content": msg["content"]})
    calls = msg.get("tool_calls", [])
    if not isinstance(calls, list):
        return
    for call in calls:
        if (not isinstance(call, dict) or "arguments" not in call
                or not all(isinstance(call.get(k), str) and call[k] for k in ("id", "name"))):
            return
        parts.append({"type": "tool_call", "id": call["id"], "name": call["name"], "arguments": call["arguments"]})
    if parts:
        return [{"role": "assistant", "parts": parts}]


def prepare(source, items):
    if source.name != "acp_otel":
        return
    intervals = {}
    groups = defaultdict(list)
    for span in items:
        if span["origin"] != "agent_native" or span["scope"].get("name") != "zeroclaw":
            continue
        name, attrs = span["name"], span["attributes"]
        if name == "tool_call.start" and span["kind"] == "tool":
            span["kind"] = "span"
        if name not in ("llm.request", "llm.response") or name != attrs.get("gen_ai.operation.name"):
            continue
        if name == "llm.response" and (messages := _parts(attrs)):
            span["kind"] = "model"
            span["attributes"] = {**attrs, "gen_ai.output.messages": messages}
        if (span["parent_span_id"] and span.get("start_time_unix_nano")
                and all(isinstance(attrs.get(k), str) and attrs[k] for k in ("zeroclaw.turn_id", "gen_ai.request.model"))):
            groups[span["trace_id"], span["parent_span_id"], attrs["zeroclaw.turn_id"],
                   attrs.get("gen_ai.request.model")].append(span)
    # Overlapping requests lack a shared call ID. Discard the entire
    # overlapping group instead of guessing an order for the responses.
    for events in groups.values():
        pending = []
        overlap = False
        for event in sorted(events, key=lambda s: int(s["start_time_unix_nano"])):
            if event["name"] == "llm.request":
                overlap |= bool(pending)
                pending.append(event)
                continue
            if len(pending) == 1 and not overlap:
                intervals[event["trace_id"], event["span_id"]] = (
                    int(pending[0]["start_time_unix_nano"]), int(event["start_time_unix_nano"]))
            if pending:
                pending.pop()
                if not pending:
                    overlap = False
    source.model_pairs = lambda models, network: _pairs(models, network, intervals)


def _matches(output, wire):
    from .native_acp import same_reply

    if same_reply(output, wire):
        return True
    # ZeroClaw can omit boundary newlines in assistant text accompanying
    # tool calls. Require exact ordered IDs, names and arguments. Keep
    # the actual wire text in ATIF and both original refs.
    reply = wire.get("client_output") or wire["output"]
    text = reply.get("text")
    return bool(output.get("tool_calls") and isinstance(text, str)
                and output["text"] == text.strip("\n")
                and same_reply({**output, "text": text}, wire))


def _pairs(models, network, intervals):
    pairs, counts = [], Counter()
    candidates = [(wire, clock(wire["timestamp"])) for wire in network]
    for record in models:
        refs = record.get("agent_otel", [])
        if len(refs) != 1 or record["status"] != "complete":
            continue
        window = intervals.get((refs[0]["trace_id"], refs[0]["span_id"]))
        if not window:
            continue
        output = record["output"]
        for wire, when in candidates:
            # A disconnected stream can have emitted a finished reply before
            # its transport failure. Keep the failure, frames and exact error
            # reference, even when ZeroClaw consumed the entire tool call.
            terminal = (wire["status"] == "error" and wire.get("terminal_failure")
                        and wire.get("stream") and wire["output"].get("finish_reason") in ("stop", "tool_calls"))
            if (when and window[0] <= when["unix_nano"] <= window[1] and compatible(record, wire)
                    and (wire["status"] == "complete" or terminal) and output.get("model") == wire["input"].get("model")
                    and _matches(output, wire)):
                pairs.append((record, wire))
                counts["span", record["id"]] += 1
                counts["wire", wire["id"]] += 1
    for record, wire in pairs:
        if counts["span", record["id"]] == counts["wire", wire["id"]] == 1:
            for key in ("input", "output", "client_output", "raw_request", "raw_response",
                        "stream", "status", "terminal_failure"):
                if key in wire:
                    record[key] = wire[key]
            record["source"] = "wire"
            yield record, wire
