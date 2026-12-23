"""Bitterbot closes agent.tool.<name> in embedded-subscribe.handlers.tools.ts."""
from collections import Counter, defaultdict

from agentbench.observe.tool_links import compatible
from ..evidence.clock import clock
from .receipts import history_receipt


def prepare(source, items):
    emitted = defaultdict(list)
    for wire in source.network:
        for call in (wire.get("client_output") or wire["output"]).get("tool_calls") or []:
            if isinstance(call.get("id"), str):
                emitted[call["id"]].append((wire, call))
    spans = [s for s in items if s["origin"] == "agent_native" and s["scope"].get("name") == "bitterbot"
             and s["name"].startswith("agent.tool.") and s["kind"] == "span"]
    ids = Counter(s["attributes"].get("tool.call_id") for s in spans
                  if isinstance(s["attributes"].get("tool.call_id"), str))
    for span in spans:
        attrs = span["attributes"]
        cid, name, error = attrs.get("tool.call_id"), attrs.get("tool.name"), attrs.get("tool.is_error")
        if (not isinstance(cid, str) or not cid or ids[cid] != 1 or len(emitted[cid]) != 1
                or not name or span["name"] != f"agent.tool.{name}"
                or type(error) is not bool or not attrs.get("agent.run_id") or not span.get("end_time_unix_nano")
                or (not error and span["status"].get("code") == 2)):
            continue
        wire, call = emitted[cid][0]
        requested = clock(wire["timestamp"])
        if (call.get("name") != name or not compatible(span, wire) or not requested
                or not span.get("start_time_unix_nano")
                or not requested["unix_nano"] <= int(span["start_time_unix_nano"]) <= int(span["end_time_unix_nano"])
                or wire["raw_response"].get("truncated") or wire["status"] != "complete"):
            continue
        receipt = history_receipt(span, call, source.network)
        if receipt:
            receipt["execution_status"] = "error" if error else "succeeded"
            span.update(kind="tool", tool_call_id=cid, history_receipt=receipt)
