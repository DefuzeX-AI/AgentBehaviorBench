"""Route a turn's recorded replies. Only the replay writer consumes this index."""
import json
import re
from collections import Counter
from itertools import groupby
from os.path import commonprefix

from agentbench.trajectory.content import model_output

from .case import source_payload


# Keep the label and separator. Dates, times and decimal values are not coordinates.
_LABELLED_INTEGER = re.compile(r"(?<=[^\W\d_])([ \t:=#]+)\d+(?![\w./:-])")


def _hints(request):
    """Newest tool results identify a continuation; earlier results belong to its ancestors."""
    body = source_payload(request) or {}
    messages = [m for m in body.get("messages") or () if isinstance(m, dict)]
    results = set()
    for message in reversed(messages):
        if message.get("role") != "tool":
            break
        if message.get("tool_call_id"):
            results.add(message["tool_call_id"])
    tools = frozenset(t.get("function", t).get("name") for t in body.get("tools") or ()
                      if isinstance(t, dict) and t.get("function", t).get("name"))

    def last(*roles):
        return next((m.get("content") for m in reversed(messages) if m.get("role") in roles), None)

    return {"tool_call_id": results, "assistant": last("assistant"), "tools": tools,
            "system": last("system", "developer") or body.get("system"), "user": last("user")}


def _overlap(text, recorded):
    """A prompt can gain context in the middle while keeping its task and output format."""
    if not isinstance(recorded, str) or not recorded:
        return 0
    prefix = len(commonprefix((text, recorded)))
    suffix = len(commonprefix((text[::-1], recorded[::-1])))
    shared = min(prefix + suffix, len(text), len(recorded))
    return shared if shared * 2 >= min(len(text), len(recorded)) else 0


def _position(text, siblings, pending):
    """Compare labelled coordinates in sibling prompts, ignoring regenerated prose."""
    prompts = [pending[k][1]["user"] for k in siblings]
    if len(prompts) < 2 or not all(isinstance(p, str) for p in prompts):
        return None
    incoming = text.splitlines()
    rows = [p.splitlines() for p in prompts]
    if any(len(row) != len(incoming) for row in rows):
        return None

    positions = set(siblings)
    consistent = set(siblings)
    labelled = False
    for line, values in zip(incoming, zip(*rows)):
        if len(set(values)) == 1:
            if line != values[0]:
                return None
            continue
        matches = {k for k, value in zip(siblings, values) if value == line}
        if matches:
            consistent &= matches
        if len({tuple(_LABELLED_INTEGER.split(v)) for v in values}) == 1:
            labelled = True
            positions &= matches
    if not labelled:
        return None
    if len(positions) == 1 and positions <= consistent:
        return next(iter(positions)), "user_position"
    # Unknown or contradictory coordinates cannot be resolved by a long shared prefix.
    return siblings[0], "order_fallback"


def _streaming(item):
    return item.response["content_type"].lower().startswith("text/event-stream")


def _generated_strings(text):
    """A parent may produce its child's instructions as text or a structured field."""
    if isinstance(text, str) and text:
        yield text
        if text.lstrip().startswith("{"):
            try:
                # Some replies include prose after the structured object.
                value, _ = json.JSONDecoder().raw_decode(text.lstrip())
            except ValueError:
                return
            yield from (v for v in value.values() if isinstance(v, str) and v)


class ReplayRouter:
    """Use arrival order for ties. A quiet network interval is not a branch boundary."""

    def __init__(self, exchanges):
        self.turns = {}
        self.parallel = set()
        self.generated = {}
        for turn, group in groupby(exchanges, key=lambda e: e.turn):
            items = list(group)
            windows = Counter(item.window for item in items)
            if len(windows) == len(items):
                continue
            self.parallel.update((turn, w) for w, count in windows.items() if count > 1)
            pending = self.turns[turn] = {}
            self.generated[turn] = set()
            producers = {}
            for item in items:
                hints = _hints(item.request)
                parents = {producers[i] for i in hints["tool_call_id"] if i in producers}
                output = model_output(item.response["client_payload"])
                pending[item.original_id] = (item, hints, parents, output["text"])
                for call in output["tool_calls"]:
                    if call["id"]:
                        producers[call["id"]] = item.original_id

    def take(self, next_item, request):
        # The provider's position counts calls, not indices once a later reply was used.
        turn = next_item.turn
        pending = self.turns.get(turn)
        stream = (source_payload(request) or {}).get("stream")
        if pending is None:
            if isinstance(stream, bool) and stream != _streaming(next_item):
                return None, "unmatched_stream"
            return next_item, "order"

        first = next(iter(pending.values()))[0]
        ready = [key for key, (item, _, parents, _) in pending.items()
                 if parents.isdisjoint(pending) and (not isinstance(stream, bool) or stream == _streaming(item))]
        if not ready:
            return None, "unmatched_stream"

        hints = _hints(request)
        system = hints["system"]
        generated = self.generated[turn]
        if isinstance(system, str) and system in generated:
            # An extra child must not consume a sibling's only compatible response.
            ready = [k for k in ready if pending[k][1]["system"] == system]
            if not ready:
                return None, "unmatched_branch"

        current = [k for k in ready if pending[k][0].window == first.window]
        parallel = (turn, first.window) in self.parallel
        reason = "order"
        if parallel:
            reason = "only_ready" if len(current) == 1 else "order_fallback"
        # Look past a historical gap for delayed siblings. Preserve serial order for
        # the rest of the turn unless there is a branch or wire-format signal.
        if parallel or not current or hints["tool_call_id"]:
            key, signal = _choose(ready, current, pending, hints)
            if not current and not signal and hints["system"] != pending[key][1]["system"]:
                return None, "unmatched_branch"
            if key not in current or len(current) > 1:
                reason = signal or ("stream" if not current else reason)
        else:
            key = current[0]
        item, _, _, text = pending.pop(key)
        generated.update(_generated_strings(text))
        return item, reason


def _choose(ready, current, pending, hints):
    """Rank compatible calls by evidence. Missing hints do not invalidate replay."""
    reason = None
    window = set(current)
    for field, value in hints.items():
        if not value:
            continue
        matches = [key for key in ready if pending[key][1][field] == value]
        if not matches and field == "user" and isinstance(value, str):
            position = _position(value, [k for k in ready if k in window], pending)
            if position:
                return position
            scores = {key: _overlap(value, pending[key][1][field]) for key in ready}
            best = max(scores.values())
            matches = [key for key in ready if best and scores[key] == best]
            field = "user_overlap"
        if matches:
            ready = matches
            reason = field
            if len(ready) == 1:
                return ready[0], field
    # A shared hint can exclude later windows without identifying a sibling.
    return ready[0], None if len(window.intersection(ready)) > 1 else reason
