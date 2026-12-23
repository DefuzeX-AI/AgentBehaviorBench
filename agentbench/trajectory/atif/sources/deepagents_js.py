"""Retain native LangChain JS graph ancestry for units that declare delegation."""
from agentbench.trajectory.evidence import references
from agentbench.trajectory.integrations import decode_value as decode
from agentbench.trajectory.integrations.openinference import LANGCHAIN_JS_SCOPE
from ..contracts import stable_id
from .acp_otel import AcpOtelSource
from .base import Recorded, _exported


class DeepAgentsJsSource(AcpOtelSource):
    name = "deepagents_js"

    def recorded(self, index, *, include_network, issues):
        self.spans = {}
        return Recorded([], [], self.spans, [])

    def adopt(self, item, issues):
        record = super().adopt(item, issues)
        if item["scope"].get("name") != LANGCHAIN_JS_SCOPE:
            return record
        attrs = item["attributes"]
        kind = attrs.get("openinference.span.kind", "").lower()
        span = _exported(item, kind)
        sid = span["id"]
        parent = item["parent_span_id"]
        metadata = decode(attrs.get("metadata"))
        self.spans[sid] = {
            **span, "native_id": item["span_id"], "row_id": sid, "name": item["name"],
            "parent": stable_id("agent_otel", item["trace_id"], parent) if parent else None,
            "metadata": metadata if isinstance(metadata, dict) else {},
            "source_file": item["ref"]["file"], "evidence": references([item["ref"]]),
            "input": decode(attrs.get("input.value")), "tool_call_id": item.get("tool_call_id"),
            "status": "error" if item.get("status", {}).get("code") in (2, "STATUS_CODE_ERROR")
                      else "complete" if item.get("end_time") else "incomplete",
        }
        if record is not None:
            record["span"] = sid
        return record
