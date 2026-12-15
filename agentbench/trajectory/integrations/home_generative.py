"""Home Assistant's action node returns a LangChain ToolMessage, even on error."""
from collections import defaultdict

from . import decode_json
from .receipts import same
from .span_receipts import corroborated


def _last(attrs, key, kind):
    payload = decode_json(attrs.get(key))
    messages = payload.get("messages") if isinstance(payload, dict) else None
    if not isinstance(messages, list) or not messages or (kind == "tool" and len(messages) != 1):
        return {}
    msg = messages[-1]
    if isinstance(msg, dict) and msg.get("type") == kind and isinstance(msg.get("data"), dict):
        return msg["data"]
    return {}


def prepare(source, items):
    candidates, children = [], defaultdict(list)
    for span in items:
        if span["scope"].get("name") != "openinference.instrumentation.langchain":
            continue
        if span["kind"] == "tool":
            children[span["trace_id"], span["parent_span_id"]].append(span)
        attrs = span["attributes"]
        if (span["kind"] == "span" and span["name"] == "action"
                and attrs.get("openinference.span.kind") == "CHAIN"):
            result = _last(attrs, "output.value", "tool")
            candidates.append((span, result.get("tool_call_id"), result.get("name")))
    for span, call, receipt in corroborated(source.network, candidates):
        attrs = span["attributes"]
        result = _last(attrs, "output.value", "tool")
        emitted = _last(attrs, "input.value", "ai").get("tool_calls")
        expected = {"name": call["name"], "args": call["arguments"], "id": call["id"], "type": "tool_call"}
        status = result.get("status")
        if (not same(emitted, [expected]) or status not in ("success", "error")
                or not same(result.get("content"), receipt["value"])
                or (status == "success" and span["status"].get("code") == 2)):
            continue
        # Reuse a matching child TOOL rather than counting its parent CHAIN twice.
        nested = children[span["trace_id"], span["span_id"]]
        if len(nested) > 1:
            continue
        tool = nested[0] if nested else span
        if nested:
            child = decode_json(tool["attributes"].get("output.value"))
            # LangChain assigns a fresh message UUID at the node boundary.
            data = child.get("data") if isinstance(child, dict) else None
            if (not isinstance(data, dict) or child.get("type") != "tool"
                    or not same({**data, "id": None}, {**result, "id": None})
                    or tool["name"] != call["name"] or not tool.get("end_time")
                    or (status == "success" and tool["status"].get("code") == 2)):
                continue
        if tool.get("tool_call_id") not in (None, call["id"]):
            continue
        tool.update(kind="tool", tool_call_id=call["id"], tool_message=result, action_args=emitted[0]["args"])
        if nested:
            tool["action_ref"] = {k: span["ref"][k] for k in ("file", "line")}
