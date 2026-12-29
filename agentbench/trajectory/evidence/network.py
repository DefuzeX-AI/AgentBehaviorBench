"""Read model traffic and reconstruct recorded streaming payloads."""
from copy import deepcopy
import json
from pathlib import Path

from agentbench.observe.tool_links import SCOPE_KEYS

from ..atif import BUILDER_VERSION
from ..content import model_input, model_output
from ..integrations import gemini_cli
from . import NETWORK, _data, _event, references
from .clock import NETWORK_LEAD, clock


def history_call(messages, position, emitted):
    """Find the sole preceding assistant function with this ID, before comparing arguments."""
    if messages[position].get("name") not in (None, emitted.get("name")):
        return None
    matches = []
    for index, message in enumerate(messages):
        if not isinstance(message, dict) or message.get("role") != "assistant" or not message.get("tool_calls"):
            continue
        if not isinstance(message["tool_calls"], list) or any(
            not isinstance(call, dict) or not isinstance(call.get("function"), dict)
            for call in message["tool_calls"]
        ):
            return None
        matches.extend((index, call) for call in message["tool_calls"] if call.get("id") == emitted["id"])
    if len(matches) == 1 and matches[0][0] < position and matches[0][1]["function"].get("name") == emitted.get("name"):
        return matches[0][1]


def history_matches(messages, position, emitted, *, strict=False):
    """Require one preceding assistant call with the same ID, name and arguments."""
    raw = history_call(messages, position, emitted)
    if raw is None:
        return False
    message = {"tool_calls": [raw]}
    call, = model_output({"choices": [{"message": message}]})["tool_calls"]
    return (call == emitted
            and (not strict or json.dumps(call, sort_keys=True) == json.dumps(emitted, sort_keys=True))
            and bool(emitted.get("name")) and isinstance(emitted.get("arguments"), dict))


def wire_calls(index):
    return [row for row in index.rows if row['kind'] == 'chat' and row.get('_request')]


def wire_stream(records):
    """Native SSE payloads for one indexed call, in recorded sequence order.

    Match the desktop projection: replaying a sequence replaces that frame,
    while distinct call IDs are already isolated by the interaction index.
    Transport chunk metrics are never interpreted as content.
    """
    frames = {}
    for record in records:
        data = _data(record)
        sequence = data.get('sequence')
        if _event(record) == 'llm_delta' and type(sequence) is int and sequence > 0:
            frames[sequence] = data.get('payload')
    return {'events': [value for _, value in sorted(frames.items())]} if frames else None


def _parsed(data):
    """A wire record without the unparsed copies of the body it already holds parsed."""
    return deepcopy({key: value for key, value in data.items() if key not in ("raw_body", "source_raw_body", "source_payload")})


def terminal_failure(records):
    """A documented failed exchange still has a request, every frame and a terminal error."""
    if len(records) < 2 or _event(records[0]) != "llm_request" or _event(records[-1]) != "llm_error":
        return None
    request, error = _data(records[0]), _data(records[-1])
    call_id = request.get("call_id")
    if not call_id or not request.get("payload") or not error.get("error_code") or not error.get("error"):
        return None
    expected = {"llm_delta": 1, "llm_chunk": 1}
    for record in records:
        data = _data(record)
        if data.get("call_id") != call_id or data.get("truncated"):
            return None
    for record in records[1:-1]:
        event, data = _event(record), _data(record)
        if event == "llm_response" and len(records) == 3 and data.get("status") == error.get("upstream_status"):
            if type(data.get("status")) is int and data["status"] >= 400:
                continue
        if event not in expected or type(data.get("sequence")) is not int or data["sequence"] != expected[event]:
            return None
        if event == "llm_delta" and data.get("payload") is None:
            return None
        expected[event] += 1
    if expected["llm_chunk"] > 1 and expected["llm_delta"] == 1:
        return None
    cancelled = error["error"] == "stream reset by client (CANCEL)"
    return {"status": "cancelled" if cancelled else "failed", "code": error["error_code"],
            "evidence": [{"file": records[-1]["file"], "line": records[-1]["line"]}]}


def finished_tool_stream(wire):
    """A terminal transport error may follow an already finished OpenAI tool turn."""
    if not wire.get("terminal_failure") or not wire.get("stream") or wire.get("identity_conflicts"):
        return False
    calls = wire["output"].get("tool_calls") or []
    if not calls or any(not c.get("name") or not isinstance(c.get("arguments"), dict) for c in calls):
        return False
    ids, names = {}, {}
    finished = False
    for frame in wire["stream"]["events"]:
        choices = frame.get("choices") if isinstance(frame, dict) else None
        if choices == [] and frame.get("usage") and finished:
            continue
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            return False
        choice = choices[0]
        delta = choice.get("delta")
        if choice.get("index") != 0 or not isinstance(delta, dict) or choice.get("finish_reason") not in (None, "tool_calls"):
            return False
        # Some providers repeat the finish marker in the final usage-only frame.
        if finished and (not frame.get("usage") or delta.get("tool_calls") or delta.get("content")):
            return False
        parts = delta.get("tool_calls") or []
        if not isinstance(parts, list):
            return False
        for part in parts:
            if not isinstance(part, dict) or type(part.get("index")) is not int:
                return False
            slot = part["index"]
            cid = part.get("id")
            if cid and (not isinstance(cid, str) or ids.setdefault(slot, cid) != cid):
                return False
            function = part.get("function")
            if not isinstance(function, dict):
                return False
            name = function.get("name")
            if name and names.setdefault(slot, name) != name:
                return False
        finished |= choice.get("finish_reason") == "tool_calls"
    return (finished and len(ids) == len(calls) == len(set(ids.values()))
            and all(c.get("id") and ids.get(i) == c["id"] and names.get(i) == c["name"] for i, c in enumerate(calls)))


def interrupted_emissions(network):
    """Retain only attribution, calls and pointers after wire/span pairing."""
    return [{**{key: wire.get(key) for key in SCOPE_KEYS}, "call_id": wire["call_id"],
             "calls": wire["output"]["tool_calls"], "evidence": wire["evidence"]}
            for wire in network if finished_tool_stream(wire)]


class LiveWire:
    """Per-buffer wire index. Only a newly extended call needs decoding again.

    The wire-only index has no framework contexts. Use the same InteractionIndex
    and decoder for each call, retaining the original file positions and sort
    order. Leave cross-call native records to the full index.
    """

    def __init__(self):
        self.rows = []
        self._groups = {}
        self._parsed = {}
        self._options = None
        self._full = False

    def append(self, record):
        row = record["raw"]
        self.rows.append(record)
        if row.get("event") == "native_model_call":
            self._full = True
        key = str(row["data"].get("call_id") or "")
        self._groups.setdefault(key, []).append(record)
        self._parsed.pop(key, None)

    def models(self, lead, version):
        from agentbench.observe.interactions import InteractionIndex, interaction_order

        if self._full:
            index = InteractionIndex(Path(), (), rows=self.rows)
            return network_models(index, lead=lead, version=version)
        if self._options != (lead, version):
            self._options = lead, version
            self._parsed.clear()
        result = []
        for key, records in self._groups.items():
            if key not in self._parsed:
                index = InteractionIndex(Path(), (), rows=records)
                self._parsed[key] = network_models(index, lead=lead, version=version)
            for model in self._parsed[key]:
                # Associations may add scope, sources and evidence to this
                # snapshot. The original provider payloads are read-only.
                result.append({**model, "sources": list(model["sources"]),
                               "evidence": list(model["evidence"])})
        result.sort(key=interaction_order)
        return result


def network_models(index, *, lead=NETWORK_LEAD, version=BUILDER_VERSION):
    """Every model call the interceptor recorded, in the shape of a model record."""
    if isinstance(index, LiveWire):
        return index.models(lead, version)
    models = []
    for wire in wire_calls(index):
        records = index.groups[wire["id"]]
        request, response = _data(wire.get("_request")), _data(wire.get("_response"))
        answered = wire.get("_response") is not None
        stream = None if answered else wire_stream(records)
        # An answered call is its request and its response; the stream frames
        # between them repeat the response and are not cited one by one.
        cited = [wire["_request"], wire["_response"]] if answered else records
        failed = wire.get("status") == "failed"
        failure = terminal_failure(records) if version >= 14 and failed and not wire.get("identity_conflicts") else None
        if failure:
            cited = records
        output = model_output(response.get("payload") if answered else stream)
        client = gemini_cli.client_output(response, output)
        collisions = gemini_cli.tool_ids(client)["ambiguous_tool_ids"] if client is not None else []
        if client is None and response.get("client_payload") is not None:
            client = model_output(response["client_payload"])
        models.append({
            "run_id": wire.get("run_id"), "case_id": wire.get("case_id"), "attempt_id": wire.get("attempt_id"),
            # The wire names no Input, invocation or session of its own.
            "input_id": None, "invocation_id": None, "native_session_id": None,
            "identity_conflicts": wire.get("identity_conflicts"),
            "id": wire["id"], "kind": "model", "source": "wire", "call_id": wire.get("call_id"), "span": None,
            "input": model_input(request.get("payload")),
            "output": output, "client_output": client,
            "framework_output": None, "raw_request": _parsed(request), "raw_response": _parsed(response),
            "stream": deepcopy(stream), "error": None,
            "status": "error" if failed else "complete" if answered else "incomplete",
            "timestamp": wire.get("timestamp"), "ended_at": wire.get("ended"), "evidence": references(cited),
            "sources": [NETWORK], "clock": clock(wire.get("timestamp"), lead)})
        if collisions:
            models[-1]["ambiguous_tool_ids"] = collisions
        if failure:
            models[-1]["terminal_failure"] = failure
    return models
