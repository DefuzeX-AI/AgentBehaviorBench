"""Project ACP delivery onto existing root steps after call ownership is known.

The exact segment join in association.py supplies identity evidence. This
second pass only changes presentation. In particular it cannot prove that
a model call succeeded, assign a session, or turn a preview into a receipt.
"""
from collections import Counter
from itertools import groupby

from agentbench.observe.tool_links import compatible
from agentbench.trajectory.evidence import ACP
from agentbench.trajectory.evidence.clock import clock
from agentbench.trajectory.integrations.acp import completion_footer


def _text(chunk):
    return chunk["data"]["update"]["content"]["text"]


def _refs(chunks):
    return [ref for chunk in chunks for ref in chunk["evidence"]]


def _matches(agent, models, segments, chunks):
    # Match complete model messages at recorded chunk boundaries. A tool
    # lifecycle event can interrupt one message, or several messages can
    # arrive between two such events. A quote inside a chunk is not a match.
    stream = "".join(segment["text"] for segment in segments)
    boundaries = {0: 0}
    offset = 0
    for index, chunk in enumerate(chunks, 1):
        offset += len(_text(chunk))
        boundaries[offset] = index
    footers = {}
    offset = 0
    for segment in segments:
        offset += len(segment["text"])
        footer = completion_footer(agent, segment["text"])
        if footer:
            footers[offset - len(footer)] = (offset, footer)

    counts = Counter(step.message for _, step in models)
    candidates = []
    for when, step in models:
        text = step.message
        if counts[text] != 1:
            continue
        start = stream.find(text)
        if start == -1 or start not in boundaries or stream.find(text, start + 1) >= 0:
            continue
        stop = start + len(text)
        end, footer = footers.get(stop, (stop, ""))
        if end not in boundaries:
            continue
        left, right = boundaries[start], boundaries[end]
        first = clock(chunks[left].get("timestamp"))
        if not first or first["unix_nano"] < when:
            continue
        abb = step.extra["abb"]
        repeat = ACP in abb.get("sources", ())
        if repeat:
            # Open Interpreter may emit the completed item again after a
            # tool update. Retain the delivery event, even when text is shared.
            prior = [ref for ref in abb["model_record"]["evidence"]
                     if ref["file"] == chunks[left]["evidence"][0]["file"]]
            if (agent != "open-interpreter" or len(prior) < 2 or right != left + 1
                    or max(ref["line"] for ref in prior) >= chunks[left]["evidence"][0]["line"]):
                continue
        candidates.append((left, right, step, footer, repeat))

    # Overlapping candidates leave the identity ambiguous. Keep their text.
    candidates.sort(key=lambda item: item[0])
    last = 0
    for i, match in enumerate(candidates):
        left, right = match[:2]
        if left >= last and (i + 1 == len(candidates) or right <= candidates[i + 1][0]):
            yield match
        last = max(last, right)


def _residual(chunks):
    return {"text": "".join(map(_text, chunks)), "clock": clock(chunks[0].get("timestamp")),
            "evidence": _refs(chunks)}


def _project(agent, models, segments):
    chunks = [event for segment in segments for event in segment["chunks"]]
    matched = set()
    for left, right, step, footer, repeat in _matches(agent, models, segments, chunks):
        delivery = {"timestamp": chunks[left]["timestamp"], "evidence": _refs(chunks[left:right])}
        if footer:
            delivery["status"] = footer
        if repeat:
            delivery["repeated"] = True
        abb = step.extra["abb"]
        if not repeat:
            abb["sources"] = [*abb.get("sources", ()), ACP]
        abb.setdefault("acp_deliveries", []).append(delivery)
        matched.update(range(left, right))

    # Keep commands, failure notices and other unmatched output at their
    # original positions, including separate prefixes and suffixes.
    offset = 0
    for segment in segments:
        stop = offset + len(segment["chunks"])
        for covered, indices in groupby(range(offset, stop), matched.__contains__):
            if not covered:
                yield _residual([chunks[i] for i in indices])
        offset = stop


def project_replies(bundle, rows, starts, segments):
    """Only match inside one known prompt, session and contiguous run of unclaimed segments."""
    times = sorted(starts.values(), key=lambda start: start["unix_nano"])
    windows = {(start["file"], start["line"]): (start["unix_nano"], end["unix_nano"] if end else None)
               for start, end in zip(times, times[1:] + [None])}

    def group(pair):
        index, segment = pair
        prompt = segment["prompt"]
        ref = prompt["evidence"][0] if prompt and prompt.get("evidence") else {}
        # A gap in the segment numbers is an already claimed or foreign reply.
        return segment["number"] - index, (ref.get("file"), ref.get("line")), segment["session"]

    for (_, origin, session), items in groupby(enumerate(segments), group):
        batch = [segment for _, segment in items]
        prompt = batch[0]["prompt"]
        window = windows.get(origin)
        if not window or not session or (prompt.get("data") or {}).get("session_id") != session:
            yield from batch
            continue
        start, end = window
        scope = {**prompt["data"], "native_session_id": session}
        if not all(compatible(scope, chunk["data"]) for segment in batch for chunk in segment["chunks"]):
            yield from batch
            continue
        models = []
        for when, _, step in rows:
            if when[0] or when[1] < start or (end is not None and when[1] >= end):
                continue
            abb = (step.extra or {}).get("abb", {})
            model = abb.get("model_record")
            if (model and not abb.get("owner") and not model.get("context_operation")
                    and not model.get("terminal_failure") and model.get("status") not in {"incomplete", "error"}
                    and isinstance(step.message, str) and step.message.strip() and compatible(model, scope)):
                models.append((when[1], step))
        yield from _project(bundle.run.get("agent_id"), models, batch)
