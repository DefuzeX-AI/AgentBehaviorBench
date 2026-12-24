"""Bub can evict the earliest span attributes as conversation history grows."""
from collections import Counter, defaultdict

from agentbench.observe.tool_links import compatible


def _response_id(wire):
    payload = wire["raw_response"].get("payload") or wire.get("stream")
    if not isinstance(payload, dict):
        return None
    events = payload.get("events", [payload])
    if not isinstance(events, list):
        return None
    ids = {e["id"] for e in events if isinstance(e, dict) and isinstance(e.get("id"), str)}
    return next(iter(ids)) if len(ids) == 1 else None


def prepare(source, items):
    from ..evidence.otel import inference
    from .native_acp import bind, confirmed_exchanges, same_reply

    # Only recover the missing classifier. The original request can also
    # have been evicted, so keep it on the wire record with its own evidence.
    source.model_pairs = confirmed_exchanges
    by_id = defaultdict(list)
    for wire in source.network:
        if rid := _response_id(wire):
            by_id[rid].append(wire)
    spans = [s for s in items if s["origin"] == "agent_native" and s["scope"].get("name") == "bub"
             and s["name"].startswith("chat ")]
    counts = Counter(s["attributes"].get("gen_ai.response.id") for s in spans
                     if isinstance(s["attributes"].get("gen_ai.response.id"), str))
    for span in spans:
        attrs = span["attributes"]
        rid = attrs.get("gen_ai.response.id")
        if (span["kind"] != "span" or attrs.get("gen_ai.operation.name") or not span.get("end_time")
                or span["status"].get("code") == 2 or not isinstance(rid, str)
                or counts[rid] != 1 or len(by_id[rid]) != 1):
            continue
        wire = by_id[rid][0]
        model = attrs.get("gen_ai.request.model")
        if not model or model != wire["input"].get("model") or not compatible(span, wire):
            continue
        decoded = inference(span)
        if not decoded or not same_reply(decoded["output"], wire):
            continue
        reply = decoded["output"]
        kind = "reply_text"
        if reply.get("tool_calls"):
            kind = "reply_with_tool" if reply["text"].strip() else "tool_call"
        bind(span, wire, kind)
