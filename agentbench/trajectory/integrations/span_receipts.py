"""Verify a terminal tool span against the emitting call and its recorded history."""
from collections import defaultdict

from agentbench.observe.tool_links import compatible
from ..evidence.clock import clock
from .receipts import history_receipt


def corroborated(network, candidates):
    """Require one emission and one proposed execution per ID, in causal order."""
    calls = defaultdict(list)
    for wire in network:
        for call in (wire.get("client_output") or wire["output"]).get("tool_calls") or []:
            if isinstance(call.get("id"), str):
                calls[call["id"]].append((wire, call))
    groups = defaultdict(list)
    for span, cid, name in candidates:
        if isinstance(cid, str) and cid:
            groups[cid].append((span, name))
    for cid, group in groups.items():
        if len(group) != 1 or len(calls[cid]) != 1:
            continue
        span, name = group[0]
        wire, call = calls[cid][0]
        requested = clock(wire["timestamp"])
        if (not name or name != call.get("name") or not compatible(span, wire)
                or not requested or not span.get("start_time_unix_nano") or not span.get("end_time_unix_nano")
                or not requested["unix_nano"] <= int(span["start_time_unix_nano"]) <= int(span["end_time_unix_nano"])
                or wire["raw_response"].get("truncated") or wire["raw_request"].get("truncated")
                or wire["status"] != "complete"):
            continue
        receipt = history_receipt(span, call, network)
        if receipt:
            yield span, call, receipt
