"""An ACP Agent's own OTel export is the step record, completed by two more.

Model steps come from its inference spans and tool results from its tool
spans. The interceptor's wire record and the Agent's ACP messages recorded the
same run on their own clocks: an operation they share with a span is merged
into that span's record, and one only they recorded becomes a record of its
own (``association.py``). The records ABB writes while relaying ACP
(``framework.jsonl``) are not read.
"""
from collections import defaultdict

from agentbench.trajectory.association import merge, pair_models
from agentbench.trajectory.evidence.network import network_models
from .. import BUILDER_VERSION
from ..contracts import EvidenceIssue
from .base import Recorded, otel_model, otel_tool
from .langfuse import observation


# Historical ABB HTTP wrappers observed the same traffic as the interceptor.
# Keep their raw spans for audit, without treating them as Agent inferences.
_TRANSPORT_SCOPES = {"abb.instrumentation.model_relay", "abb.instrumentation.microcoder.curl"}


class AcpOtelSource:
    builder_version = BUILDER_VERSION
    name = "acp_otel"
    # The last model step of a turn is the reply; the delivered result is not repeated.
    reply_steps = False
    exported_steps = True
    reads_network = True
    require_model_spans = True

    def __init__(self):
        self.network = []
        self.model_pairs = pair_models
        self.non_recording_parents = {}

    def recorded(self, index, *, include_network, issues):
        return Recorded([], [], {}, [])

    def read_network(self, index):
        """Keep the wire calls until the spans are read; ``complete`` merges them."""
        self.network = network_models(index, version=self.builder_version)

    def adopt(self, item, issues):
        if self.builder_version >= 12 and item["scope"].get("name") == "langfuse-sdk":
            return observation(item, issues, version=self.builder_version)
        if item["kind"] == "tool":
            tool = otel_tool(item)
            if message := item.get("tool_message"):
                tool.update(tool_name=message["name"], input_arguments=item["action_args"], outputs=message["content"],
                            execution_status="error" if message["status"] == "error" else "succeeded")
                if item.get("action_ref"):
                    tool["evidence"].append(item["action_ref"])
            if receipt := item.get("history_receipt"):
                tool.update(outputs=receipt["value"], output_source="model_request_tool_message",
                            execution_status=receipt["execution_status"])
                tool["evidence"].append(receipt["ref"])
            return tool
        if item["kind"] == "model":
            if self.builder_version >= 16 and item["scope"].get("name") in _TRANSPORT_SCOPES:
                return None
            if self.builder_version < 12 and "gen_ai.output.messages" not in item["attributes"]:
                return None
            return otel_model(item, issues)

    def complete(self, models, tools, native, issues, other_spans):
        linked = [wire for wire in self.network if wire.get("native_observation")]
        # A pinned native reply may corroborate a wire step without recording
        # the tool arguments itself. Usage-only spans never satisfy this test.
        if self.require_model_spans and not models and not self.verified_replies():
            issues.append(EvidenceIssue("agent_otel_models_missing",
                "The Agent exported no inference span with message content"))
        exported = models + tools + linked
        # A span is exported when it ends, its parent last. An operation whose
        # parent never arrived means the export stopped before the run did, so
        # later operations of that run, such as its final reply, may be absent.
        references = [ref for record in exported for ref in record.get("agent_otel", [])]
        parents = {(ref["trace_id"], ref["span_id"]): ref.get("parent_span_id")
                   for ref in [*references, *other_spans]}

        def missing_ancestor(ref):
            trace, child, parent = ref["trace_id"], ref["span_id"], ref.get("parent_span_id")
            seen = set()
            while parent and parent not in seen:
                if (trace, parent) not in parents:
                    return self.non_recording_parents.get((trace, child)) != parent
                seen.add(parent)
                child, parent = parent, parents[trace, parent]
            return False

        cut = [record["id"] for record in exported for ref in record.get("agent_otel", [])
               if missing_ancestor(ref)]
        if cut:
            issues.append(EvidenceIssue("agent_otel_export_incomplete",
                "Operations name a parent span that was never received; the run's export is incomplete", cut))
        merge(models, tools, self.network, native, tool_ids=self.tool_ids, version=self.builder_version,
              model_pairs=self.model_pairs)
        for record in models:
            if record["source"] == "wire" and record["status"] != "complete" and not record.get("terminal_failure"):
                issues.append(EvidenceIssue("unfinished_or_failed_model", record["status"], [record["id"]]))
        _inherit_sessions(models, tools)

    native_requests = 0

    def verified_replies(self):
        # No unmatched or truncated native request may disappear behind
        # an otherwise complete set of wire responses.
        return (self.builder_version >= 17 and bool(self.network)
                and self.native_requests == len(self.network)
                and all(w.get("native_observation") in {"reply_text", "reply_with_tool", "tool_call"}
                        and len(w.get("agent_otel", ())) == 1
                        and w["agent_otel"][0]["origin"] == "agent_native" for w in self.network))


class ServiceOtelSource(AcpOtelSource):
    """A native service supplies OTLP and wire operations; its bridge records delivery."""
    name = "service_otel"
    reply_steps = True


class TauOtelSource(AcpOtelSource):
    name = "tau_acp"


def _inherit_sessions(models, tools):
    """Spread a tool's ACP session to the operations recorded beside it.

    An inference names the session of the tool calls it emitted. Operations
    exported under one parent span belong to one run of the Agent, so an
    operation without a session takes the only session known under that span.
    """
    by_call = {tool["tool_call_id"]: tool for tool in tools if tool.get("tool_call_id")}
    for model in models:
        emitted = [by_call[call["id"]] for call in model["output"].get("tool_calls") or [] if call.get("id") in by_call]
        _take(model, [tool for tool in emitted if tool.get("native_session_id")])
    groups = defaultdict(list)
    for record in models + tools:
        parents = {ref.get("parent_span_id") for ref in record.get("agent_otel", [])}
        if len(parents) == 1 and None not in parents:
            groups[(record["agent_otel"][0]["trace_id"], parents.pop())].append(record)
    for group in groups.values():
        known = [record for record in group if record.get("native_session_id")]
        for record in group:
            _take(record, known)


def _take(record, holders):
    sessions = {holder["native_session_id"] for holder in holders}
    if record.get("native_session_id") or len(sessions) != 1 or record.get("identity_conflicts"):
        return
    record["native_session_id"] = sessions.pop()
    record["session_evidence"] = [ref for holder in holders for ref in holder.get("session_evidence", [])]
