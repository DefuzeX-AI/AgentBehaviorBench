"""Project Langfuse SDK observations from the local OTLP export into ATIF."""
from agentbench.trajectory.content import framework_input, framework_output, model_input, model_output
from agentbench.trajectory.evidence import references
from agentbench.trajectory.integrations import decode_value as decode
from agentbench.trajectory.integrations.aiagents4pharma import command_adapter
from agentbench.trajectory.integrations.openinference import js_message
from agentbench.trajectory.integrations.yuxi import generation_adapter
from .. import BUILDER_VERSION
from ..contracts import EvidenceIssue, stable_id
from .base import Recorded, _exported


def generation_usage(details):
    if not isinstance(details, dict):
        return None
    # The callback may retain OpenAI totals or split them into exclusive
    # Langfuse buckets. Priority-tier counts overlap with the regular buckets.
    usage = dict(details)
    for side, target in (("input", "prompt_tokens"), ("output", "completion_tokens")):
        if target not in usage and type(details.get(side)) is int:
            usage[target] = details[side] + sum(
                value for key, value in details.items() if type(value) is int and (
                    key.startswith(side + "_") and not key.startswith(side + "_priority")
                    or side == "input" and key.startswith("cached_modality_")))
    cached = details.get("input_cache_read", details.get("input_cached_tokens"))
    if type(cached) is int:
        usage.setdefault("prompt_tokens_details", {"cached_tokens": cached})
    return usage


def observation(item, issues, *, spans=None, version=BUILDER_VERSION):
    """Read an SDK observation, optionally retaining its framework span hierarchy."""
    attrs = item["attributes"]
    if item["scope"].get("name") != "langfuse-sdk":
        return None
    prefix = "langfuse.observation."
    kind = attrs.get(prefix + "type")
    inputs = decode(attrs.get(prefix + "input"))
    output = decode(attrs.get(prefix + "output"))
    metadata_prefix = prefix + "metadata."
    metadata = {key[len(metadata_prefix):]: decode(value) for key, value in attrs.items()
                if key.startswith(metadata_prefix)}
    tool_failed = False
    if kind == "tool" and version >= 12:
        message = js_message(output, "ToolMessage")
        if version >= 13 and isinstance(output, dict):
            body = message or output
            tool_failed = body.get("status") == "error" or body.get("isError") is True
            identifier = body.get("tool_call_id")
            if identifier and (metadata.get("tool_call_id") not in (None, identifier)
                               or body.get("name") not in (None, metadata.get("tool_name") or item["name"])):
                issues.append(EvidenceIssue("tool_id_conflict", "ToolMessage and span disagree on tool identity"))
                metadata.pop("tool_call_id", None)
                output = {k: v for k, v in body.items() if k != "tool_call_id"}
            elif message:
                output = message
        elif message and message.get("name") in (None, item["name"]) and message.get("tool_call_id"):
            if metadata.get("tool_call_id") in (None, message["tool_call_id"]):
                output = message
            else:
                issues.append(EvidenceIssue("tool_id_conflict", "ToolMessage and span metadata disagree on the call ID"))
                metadata.pop("tool_call_id")
    trace_id, span_id = item["trace_id"], item["span_id"]
    sid = stable_id("agent_otel", trace_id, span_id)
    parent = item["parent_span_id"]
    failed = (tool_failed or item.get("status", {}).get("code") in (2, "STATUS_CODE_ERROR")
              or attrs.get(prefix + "level") == "ERROR")
    status = "error" if failed else "complete" if item.get("end_time") else "incomplete"
    record = _exported(item, kind)
    record.update(span=sid if spans is not None else None, status=status)
    for key in ("input_id", "invocation_id", "case_id"):
        if metadata.get("abb_" + key):
            record[key] = metadata["abb_" + key]
    tool_id = output.get("tool_call_id") if isinstance(output, dict) else None
    if version >= 12 and (not isinstance(tool_id, str) or not tool_id):
        identifier = metadata.get("tool_call_id")
        tool_id = identifier if isinstance(identifier, str) and identifier else None
    if spans is not None:
        spans[sid] = {**record, "id": sid, "row_id": sid, "native_id": span_id,
                      "source_file": item["ref"]["file"], "metadata": metadata,
                      "parent": stable_id("agent_otel", trace_id, parent) if parent else None,
                      "kind": {"tool": "tool", "generation": "llm"}.get(kind, "chain"),
                      "name": item["name"], "tool_call_id": tool_id, "input": inputs,
                      "evidence": references([item["ref"]])}
    if kind == "tool":
        tool_name = metadata.get("tool_name") if version >= 12 else None
        record.update(kind="tool", tool_call_id=tool_id, tool_name=tool_name or item["name"],
                      input_arguments=inputs, outputs=output.get("content", output) if isinstance(output, dict) else output,
                      started_at=item.get("start_time"),
                      execution_status={"complete": "succeeded", "error": "error", "incomplete": "not_observed"}[status])
    elif kind == "generation":
        if isinstance(output, str):
            output = {"content": output}
        if isinstance(output, dict) and (version < 12 or output.get("role") in (None, "assistant")) and (
                "content" in output or "tool_calls" in output):
            calls = output.get("tool_calls") or []
            if version >= 12 and output.get("role") == "assistant" and calls and all(
                    isinstance(call, dict) and isinstance(call.get("function"), dict) for call in calls):
                value = model_output({"choices": [{"message": output}]})
            else:
                value = framework_output({"generations": [[{"message": output}]]})
        elif version >= 12 and failed and output is None:
            # The callback observed the request and its exception. There
            # is no assistant reply to attach to this model invocation.
            value = framework_output(None)
        else:
            issues.append(EvidenceIssue("missing_generation_output", "Generation span lacks a recorded reply", [sid]))
            return None
        value["usage"] = generation_usage(decode(attrs.get(prefix + "usage_details")))
        value["model"] = attrs.get(prefix + "model.name")
        request = model_input(inputs) if version >= 12 and isinstance(inputs, dict) and "messages" in inputs else framework_input(inputs)
        record.update(kind="model", input=request, output=value, call_id=None,
                      client_output=None, framework_output=None, raw_request={}, raw_response={}, stream=None,
                      error=attrs.get(prefix + "status_message"))
        if status != "complete":
            issues.append(EvidenceIssue("unfinished_or_failed_model", status, [sid]))
    else:
        return None
    return record


class LangfuseSource:
    builder_version = BUILDER_VERSION
    name = "langfuse"
    reply_steps = True
    exported_steps = False
    reads_network = False

    tool_adapter = None
    generation_adapter = None

    def configure_adapters(self, agent_id):
        self.tool_adapter = command_adapter(agent_id, self.builder_version)
        self.generation_adapter = generation_adapter(agent_id, self.builder_version)

    def recorded(self, index, *, include_network, issues):
        self.spans = {}
        self.tool_results = {}
        return Recorded([], [], self.spans, [])

    def adopt(self, item, issues):
        if self.tool_adapter and item["name"] == "tools" and item["scope"].get("name") == "langfuse-sdk":
            sid = stable_id("agent_otel", item["trace_id"], item["span_id"])
            self.tool_results[sid] = decode(item["attributes"].get("langfuse.observation.output"))
        record = observation(item, issues, spans=self.spans, version=self.builder_version)
        if self.generation_adapter and record and record["kind"] == "model":
            record["output"] = self.generation_adapter(record["output"])
        return record

    def bind_tool_ids(self, bundle):
        if self.tool_adapter:
            self.tool_adapter(bundle.models, bundle.tools, self.spans, self.tool_results)

    def complete(self, models, tools, native, issues, other_spans):
        if not models:
            issues.append(EvidenceIssue("missing_langfuse_generation", "No Langfuse generation with a recorded reply"))
