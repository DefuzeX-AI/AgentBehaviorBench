"""Independent evidence of delivery or reuse. Never attribute it to an inference span."""
from collections import Counter
from itertools import groupby

from agentbench.observe.tool_links import compatible
from ..evidence.clock import clock
from . import decode_json


def _text(record):
    output = record.get("client_output") or record["output"]
    text = output.get("text")
    if isinstance(text, str) and text.strip() and not output.get("tool_calls"):
        return text


def _searchat(records, inputs, spans):
    from ..atif.replies import reply_text, result_matches

    delivered = [reply_text(i) for i in inputs]
    counts = Counter(delivered)
    unique = {text: i for text, i in zip(delivered, inputs) if text and counts[text] == 1}
    replies = Counter(map(_text, records))
    for record in records:
        text = _text(record)
        item = unique.get(text)
        if (not item or replies[text] != 1 or record["source"] != "wire" or record.get("agent_otel")
                or record["status"] != "complete" or not result_matches(item)
                or not compatible(record, item["result"])):
            continue
        record["reply_evidence"] = {"kind": "delivered_text",
                                    "pointer": {"file": item["folder"] + "/result.json", "line": None}}


def _summary(record):
    messages = record["input"].get("messages")
    return (isinstance(messages, list) and len(messages) == 2 and all(isinstance(m, dict) for m in messages)
            and messages[0].get("role") == "system" and messages[1].get("role") == "user"
            and isinstance(messages[0].get("content"), str) and messages[0]["content"].startswith(
                "Your task is to summarize a tool call & response pair to save tokens."))


def _goose(records, inputs, spans):
    # Goose concatenates a batch after the turn context. Match the entire suffix
    # in order, never a substring or the assistant output of the later call.
    batches = []
    for summary, group in groupby(records, _summary):
        if not summary:
            continue
        batch = list(group)
        if any(not _text(m) or m.get("agent_otel") or m["source"] != "wire" or
               m["raw_response"].get("truncated") or m["raw_request"].get("truncated") for m in batch):
            continue
        # A client reset can follow the final token without a response timestamp.
        # Require an observed terminal event, and a later span than the whole batch.
        times = [clock(m.get("ended_at") or (m.get("terminal_failure") and m["timestamp"])) for m in batch]
        if all(times):
            batches.append(("".join(map(_text, batch)), max(t["unix_nano"] for t in times), batch))
    counts = Counter(text for text, _, _ in batches)
    unique = {text: (end, batch) for text, end, batch in batches if counts[text] == 1}
    for span in spans:
        if (span["origin"] != "agent_native" or span["scope"].get("name") != "goose"
                or span["name"] != "stream_response_from_provider" or not span.get("start_time_unix_nano")):
            continue
        messages = decode_json(span["attributes"].get("gen_ai.input.messages"))
        if not isinstance(messages, list):
            continue
        for index, msg in enumerate(messages):
            if not isinstance(msg, dict) or msg.get("role") != "user" or not isinstance(msg.get("parts"), list):
                continue
            for part in msg["parts"]:
                if not isinstance(part, dict) or part.get("type") != "text" or not isinstance(part.get("content"), str):
                    continue
                _, marker, suffix = part["content"].rpartition("</turn-context>")
                if not marker or suffix not in unique:
                    continue
                end, batch = unique[suffix]
                if end >= int(span["start_time_unix_nano"]) or not all(compatible(span, m) for m in batch):
                    continue
                for pos, record in enumerate(batch):
                    record.setdefault("reply_evidence", {
                        "kind": "summary_in_later_input", "message_index": index, "batch_index": pos,
                        "pointer": {"file": span["ref"]["file"], "line": span["ref"]["line"]}})


def annotate_replies(agent_id, network, inputs, exported):
    adapter = {"goose": _goose, "searchat": _searchat}.get(agent_id)
    if adapter:
        exported = list(exported)
        adapter(network, inputs, exported)
    return exported
