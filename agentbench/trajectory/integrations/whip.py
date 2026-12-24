"""WHIP's nested engine spans inherit the rlm_exec tool call ID.

internal/session/otlp_export.go: toolSpan keeps tool_call_id on both levels.
Only the matching outer execution receives the ACP evidence. Retain all child
records, original IDs and their own exported evidence as standalone operations.
"""
from collections import defaultdict

from agentbench.observe.tool_links import compatible
from ..evidence.clock import clock
from .otel import chat_message_attributes
from .receipts import same


def prepare(source, items):
    """WHIP's session exporter uses OpenAI content/tool_calls, not GenAI parts."""
    from .native_acp import confirmed_exchanges

    source.model_pairs = confirmed_exchanges
    # WHIP also names the session in parallel. The default estimated lead
    # can place that wire-only request before its prompt and the main call.
    for wire in source.network:
        wire["clock"] = clock(wire["timestamp"])
    for span in items:
        attrs = span["attributes"]
        if (span["origin"] == "agent_native" and span["scope"].get("name") == "whip"
                and span["kind"] == "model" and attrs.get("whip.span.kind") == "llm"):
            span["attributes"] = chat_message_attributes(attrs)


def identify_nested(tools, network):
    calls = defaultdict(list)
    for model in network:
        output = model.get("client_output") or model["output"]
        for call in output.get("tool_calls") or []:
            if call.get("id"):
                calls[call["id"]].append(call)
    groups = defaultdict(list)
    for tool in tools:
        groups[tool.get("tool_call_id")].append(tool)
    for cid, group in groups.items():
        if len(group) < 2 or len(calls[cid]) != 1:
            continue
        call = calls[cid][0]
        outer = [t for t in group if t.get("tool_name") == "rlm_exec"]
        if (call.get("name") != "rlm_exec" or len(outer) != 1 or not call.get("arguments")
                or not same(call["arguments"], outer[0].get("input_arguments"))
                or any(t.get("identity_conflicts") or len(t.get("agent_otel", [])) != 1 for t in group)):
            continue
        parent = outer[0]["agent_otel"][0]
        children = [t for t in group if t is not outer[0]]
        refs = [t["agent_otel"][0] for t in children]
        if (parent.get("trace_id") and parent.get("span_id")
                and all(compatible(t, outer[0]) and t.get("tool_name") for t in children)
                and len({r.get("span_id") for r in refs}) == len(refs)
                and all(r.get("span_id") and r["span_id"] != parent["span_id"]
                        and r.get("trace_id") == parent["trace_id"]
                        and r.get("parent_span_id") == parent["span_id"] for r in refs)):
            for child in children:
                child["nested_under_span"] = parent["span_id"]
