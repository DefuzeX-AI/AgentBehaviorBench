"""Goose 1.51 internal model requests recorded by the network interceptor."""
from collections import Counter
from itertools import groupby

from agentbench.observe.tool_links import compatible
from ..evidence.clock import clock
from .reply_evidence import _summary, _text


_COMPACT_PREFIX = ("## Task Context\n- An llm context limit was reached when a user "
                   "was in a working session with an agent (you)\n")
_CONTINUATIONS = (
    "Your context was compacted. The previous message contains a summary of the conversation so far.",
    "Your context was compacted at the user's request. The previous message contains a summary of the conversation so far.",
)


def _operation(wire):
    messages = wire["input"].get("messages")
    if (not isinstance(messages, list) or len(messages) != 2 or wire.get("identity_conflicts")
            or wire["raw_request"].get("truncated") or wire["input"].get("tools")
            or not all(isinstance(m, dict) and isinstance(m.get("content"), str) for m in messages)):
        return None
    system, user = messages
    if system.get("role") != "system" or user.get("role") != "user":
        return None
    if _summary(wire):
        return "tool_summary"
    if (system["content"].startswith(_COMPACT_PREFIX)
            and "**Conversation History:**\n" in system["content"]
            and user["content"] == "Please summarize the conversation history provided in the system prompt."):
        return "context_compaction"


def _later(request, batch):
    """Require a subsequent request in the same log, after every terminal record."""
    if request["raw_request"].get("truncated") or request.get("identity_conflicts"):
        return False
    first = request["evidence"][0]
    return all(compatible(request, wire) and not wire["raw_response"].get("truncated")
               and (wire["status"] == "complete" or wire.get("terminal_failure"))
               and wire["evidence"][-1]["file"] == first["file"]
               and wire["evidence"][-1]["line"] < first["line"] for wire in batch)


def _compacted_input(messages, output):
    # Goose can render the raw reply as Markdown. This is a reference to
    # the next input, not a claim that the reply was delivered verbatim.
    if not output or len(messages) < 3 or not all(isinstance(m, dict) for m in messages[:3]):
        return False
    system, user, continuation = messages[:3]
    summary = user.get("content")
    marker = continuation.get("content")
    return (system.get("role") == "system" and user.get("role") == "user"
            and continuation.get("role") == "assistant" and isinstance(marker, str)
            and marker.startswith(_CONTINUATIONS) and isinstance(summary, str)
            and (summary == output or summary.startswith("# Conversation Summary\n")))


def _reuse(network):
    # The interaction index can reorder requests with identical timestamps.
    network = sorted(network, key=lambda w: (w["evidence"][0]["file"], w["evidence"][0]["line"]))
    batches = []
    for op, group in groupby(network, lambda w: w.get("context_operation")):
        if op == "tool_summary":
            batch = list(group)
            if all(_text(w) for w in batch):
                # The OpenAI request joins content blocks with newlines.
                batches.append(("\n" + "\n".join(map(_text, batch)), batch))
    counts = Counter(text for text, _ in batches)
    unique = {text: batch for text, batch in batches if counts[text] == 1}
    pending = None
    for request in network:
        if request.get("context_operation") == "context_compaction":
            pending = request
            continue
        if request.get("context_operation"):
            continue
        messages = request["input"].get("messages")
        if not isinstance(messages, list):
            pending = None
            continue
        pointer = {k: request["evidence"][0][k] for k in ("file", "line")}
        for index, msg in enumerate(messages):
            if not isinstance(msg, dict) or msg.get("role") != "user" or not isinstance(msg.get("content"), str):
                continue
            _, marker, suffix = msg["content"].rpartition("</turn-context>")
            batch = unique.get(suffix) if marker else None
            if batch and _later(request, batch):
                for pos, wire in enumerate(batch):
                    wire.setdefault("reply_evidence", {"kind": "summary_in_later_input",
                        "message_index": index, "batch_index": pos, "pointer": pointer})
        if pending and _later(request, [pending]) and _compacted_input(messages, _text(pending)):
            pending["context_update"] = {"pointer": pointer, "message_index": 1}
        pending = None


def prepare(source, items):
    if source.name != "acp_otel" or not source.network:
        return
    for wire in source.network:
        if operation := _operation(wire):
            wire["context_operation"] = operation
            # The usual 140 ms estimate can place a quick /compact before its prompt.
            wire["clock"] = clock(wire["timestamp"])
    if not any(w.get("context_operation") for w in source.network):
        return
    _reuse(source.network)
    # Identical main and summary text must not steal each other's spans. Preserve
    # the explicit summary spans already present in historical instrumented runs.
    names = {"summarize_tool_call": "tool_summary", "context_compaction": "context_compaction"}
    kinds = {(s["trace_id"], s["span_id"]): names[s["name"]] for s in items
             if s["scope"].get("name") == "goose" and s["name"] in names}
    pair = source.model_pairs

    def pairs(models, network):
        for model in models:
            refs = model.get("agent_otel") or []
            if len(refs) == 1:
                key = (refs[0]["trace_id"], refs[0]["span_id"])
                if key in kinds:
                    model["context_operation"] = kinds[key]
        for op in (None, "tool_summary", "context_compaction"):
            yield from pair([m for m in models if m.get("context_operation") == op],
                            [w for w in network if w.get("context_operation") == op])

    source.model_pairs = pairs
