"""Opt-in ACP evidence for executables without an inference span exporter."""
from datetime import timedelta

from agentbench.trajectory.evidence import ACP, NETWORK
from agentbench.trajectory.evidence.acp import reply_segments
from agentbench.trajectory.evidence.clock import clock
from agentbench.trajectory.evidence.network import network_models
from agentbench.trajectory.integrations import llxprt
from agentbench.trajectory.integrations.prompts import confirm_prompt, wrapped_prompt
from ..contracts import EvidenceIssue
from .acp_otel import AcpOtelSource


class AcpWireSource(AcpOtelSource):
    name = "acp_wire"
    require_model_spans = False

    @staticmethod
    def last_prompt(messages, expected):
        return messages[-1] if messages else {}

    def read_network(self, index):
        # No span clock to estimate. Use the actual request time, even when
        # the first round trip to the interceptor takes less than 140 ms.
        self.network = network_models(index, lead=timedelta(0), version=self.builder_version)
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
            nested = (bundle.builder_version >= 26 and tool.get("tool_id_protocol") == "dotcraft_code_mode"
                      and bool(tool.get("parent_tool_call_id")) and tool["parent_tool_call_id"] in calls)
            if ((tool["tool_call_id"] not in calls and not nested)
                    or ACP not in tool["sources"]
                    or tool["execution_status"] not in ("succeeded", "error") or tool["outputs"] is None):
                bundle.issues.append(EvidenceIssue("incomplete_acp_tool", "Missing call or terminal ACP result", [tool["id"]]))
        _validate_turns(bundle, self.last_prompt)


def _validate_turns(bundle, last_prompt):
    """A successful invocation needs a delivered reply backed by its own wire exchange."""
    from ..replies import record_turn, reply_text, result_matches, turn_scope
    from ..timeline import prompt_starts

    starts = prompt_starts(bundle)
    agent_id = bundle.run.get("agent_id") if bundle.builder_version >= 19 else None
    scopes = [turn_scope(item) for item in bundle.inputs]
    delivered = {}
    for segment in reply_segments(bundle.native_events, include_whitespace=True):
        turn = record_turn({**segment["scope"], "evidence": segment["evidence"]}, bundle.inputs, scopes)
        if turn is not None:
            delivered.setdefault(turn, []).append(segment)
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
        expected = item["record"].get("payload")
        last = last_prompt(messages, expected)
        content = last.get("content")
        # The OpenAI chat wire can encode a plain prompt as ordered text parts.
        # An image, file or other additional part is a different payload.
        if isinstance(content, list) and content and all(isinstance(p, dict) and p.get("type") == "text"
                                                         and isinstance(p.get("text"), str) for p in content):
            content = "".join(p["text"] for p in content)
        if ((last.get("role") != "user" or content != expected)
                and not wrapped_prompt(bundle, messages, expected)
                and not confirm_prompt(agent_id, exchanges, expected)):
            bundle.issues.append(EvidenceIssue("unconfirmed_acp_prompt", "First request does not match the prompt", [exchanges[0]["id"]]))
        final = exchanges[-1]
        output = final.get("client_output") or final["output"]
        delivery = delivered.get(i, [])
        segments = [part for part in delivery if part["text"].strip()]
        # Some clients return every visible assistant message in this turn.
        # Verify each ACP segment against its own ordered wire exchange.
        spoken = [model for model in exchanges if ACP in model["sources"]]
        cumulative = (len(segments) > 1 and len(spoken) == len(segments) and spoken[-1] is final
                      and "".join(part["text"] for part in delivery) == reply
                      and all(part["evidence"][0] in model["evidence"] for part, model in zip(segments, spoken)))
        if ACP not in final["sources"] or ((output.get("text") or "").strip() != reply.strip() and not cumulative):
            if agent_id == "llxprt-code" and llxprt.confirm_delivery(exchanges, delivery, reply):
                continue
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
