"""TAKT's OpenCode execution carries the ID. The result is in a later request."""
from .span_receipts import corroborated


def prepare(source, items):
    # OpenCode can emit both a dispatcher and the AI SDK's actual tool span.
    # Leave the dispatcher as evidence when the same trace already records
    # the execution. An unrelated ID or trace must not suppress a receipt.
    recorded = {(s["trace_id"], s["tool_call_id"], s["attributes"].get("gen_ai.tool.name"))
                for s in items if s["kind"] == "tool" and s["name"] == "ai.toolCall"
                and s["scope"].get("name") in ("ai", "opencode") and s.get("tool_call_id")
                and s["attributes"].get("gen_ai.tool.call.result") is not None}
    candidates = ((s, s["attributes"].get("tool.call_id"), s["attributes"].get("tool.name"))
                  for s in items if s["origin"] == "agent_native" and s["scope"].get("name") == "opencode"
                  and s["name"] == "Tool.execute" and s["kind"] == "span")
    for span, call, receipt in corroborated(source.network, candidates):
        attrs = span["attributes"]
        if source.builder_version >= 26 and (span["trace_id"], call["id"], attrs["tool.name"]) in recorded:
            continue
        code = span["status"].get("code")
        if (code not in (1, 2) or not attrs.get("session.id") or not attrs.get("message.id")
                or span.get("tool_call_id") not in (None, call["id"])):
            continue
        receipt["execution_status"] = "error" if code == 2 else "succeeded"
        span.update(kind="tool", tool_call_id=call["id"], history_receipt=receipt)
