"""Opt-in ACP evidence for executables without an inference span exporter."""
from datetime import timedelta

from ..contracts import EvidenceIssue
from .acp_otel import AcpOtelSource
from agentbench.trajectory.evidence import ACP, NETWORK
from agentbench.trajectory.evidence.clock import clock
from agentbench.trajectory.evidence.network import network_models


class AcpWireSource(AcpOtelSource):
    name = "acp_wire"
    require_model_spans = False

    def read_network(self, index):
        # No span clock to estimate. Use the actual request time, even when
        # the first round trip to the interceptor takes less than 140 ms.
        self.network = network_models(index, lead=timedelta(0))
        self.background = []

    def validate(self, bundle):
        capture = bundle.auxiliary_artifacts.get("otel/status.json") or {}
        bundle.coverage = {
            "otel_status": capture.get("status", "unknown"),
            "evidence_sources": sorted({s for r in bundle.models + bundle.tools for s in r["sources"]}),
            "background_calls": self.background,
        }
        if not bundle.models:
            bundle.issues.append(EvidenceIssue("wire_models_missing", "No main model request was recorded"))
        for model in bundle.models:
            if (NETWORK not in model["sources"] or not model["input"].get("messages")
                    or any((model.get(key) or {}).get("truncated") for key in ("raw_request", "raw_response"))):
                bundle.issues.append(EvidenceIssue("incomplete_wire_model", "Missing or truncated model evidence", [model["id"]]))
        calls = {call.get("id") for model in bundle.models
                 for call in (model.get("client_output") or model["output"]).get("tool_calls") or []}
        for tool in bundle.tools:
            if (tool["tool_call_id"] not in calls or ACP not in tool["sources"]
                    or tool["execution_status"] not in ("succeeded", "error") or tool["outputs"] is None):
                bundle.issues.append(EvidenceIssue("incomplete_acp_tool", "Missing call or terminal ACP result", [tool["id"]]))
        _validate_turns(bundle)


def _validate_turns(bundle):
    """A successful invocation needs a delivered reply backed by its own wire exchange."""
    from ..replies import record_turn, reply_text, result_matches, turn_scope
    from ..timeline import prompt_starts

    starts = prompt_starts(bundle)
    scopes = [turn_scope(item) for item in bundle.inputs]
    ends = {}
    for event in bundle.native_events:
        if event["event"] == "prompt_completed":
            turn = record_turn({**event["data"], "evidence": event["evidence"]}, bundle.inputs, scopes)
            ends[turn] = clock(event["timestamp"])
    if not bundle.inputs:
        bundle.issues.append(EvidenceIssue("missing_acp_input", "No recorded ACP input"))
    assigned = set()
    for i, item in enumerate(bundle.inputs):
        start, end = starts.get(i), ends.get(i)
        reply = reply_text(item)
        exchanges = [m for m in bundle.models if start and end and m.get("clock")
                     and start["unix_nano"] <= m["clock"]["unix_nano"] <= end["unix_nano"]]
        if not item["record"] or not reply or not result_matches(item) or not exchanges:
            bundle.issues.append(EvidenceIssue("incomplete_acp_turn", "Missing prompt, model call or result: " + item["folder"]))
            continue
        exchanges.sort(key=lambda m: m["clock"]["unix_nano"])
        assigned.update(m["id"] for m in exchanges)
        messages = exchanges[0]["input"].get("messages") or []
        if not messages or messages[-1].get("role") != "user" or messages[-1].get("content") != item["record"].get("payload"):
            bundle.issues.append(EvidenceIssue("unconfirmed_acp_prompt", "First request does not match the prompt", [exchanges[0]["id"]]))
        final = exchanges[-1]
        output = final.get("client_output") or final["output"]
        if ACP not in final["sources"] or (output.get("text") or "").strip() != reply.strip():
            bundle.issues.append(EvidenceIssue("unconfirmed_acp_reply", "Final model text does not match delivery", [final["id"]]))
    outside = [m["id"] for m in bundle.models if m["id"] not in assigned]
    if outside:
        bundle.issues.append(EvidenceIssue("unconfirmed_acp_turn", "Model request outside a recorded turn", outside))


# Pinned Zed crates/agent_settings/src/prompts/summarize_thread_prompt.txt.
_TITLE = """Generate a concise 3-7 word title for this conversation, omitting punctuation.
Go straight to the title, without any preamble and prefix like `Here's a concise suggestion:...` or `Title:`.
If the conversation is about a specific subject, include it in the title.
Be descriptive. DO NOT speak in the first person."""


class ZedEvalSource(AcpWireSource):
    name = "zed_eval"

    def read_network(self, index):
        super().read_network(index)
        # Zed forks the same conversation without system instructions or
        # tools. A user's title-like request alone is never enough to exclude it.
        contexts = [[m for m in r["input"].get("messages") or [] if m.get("role") != "system"]
                    for r in self.network if r["input"].get("tools")]
        main = []
        for record in self.network:
            messages = record["input"].get("messages") or []
            last = messages[-1] if messages else {}
            if (not record["input"].get("tools") and len(messages) > 1 and last.get("role") == "user"
                    and str(last.get("content")).strip() == _TITLE and messages[:-1] in contexts):
                refs = record["evidence"]
                self.background.append({"kind": "conversation_title", "call_id": record["call_id"],
                                        "status": record["status"], "evidence": [
                                            {"file": ref["file"], "line": ref["line"]} for ref in (refs[0], refs[-1])]})
            else:
                main.append(record)
        self.network = main
