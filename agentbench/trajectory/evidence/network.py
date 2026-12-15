"""Read model traffic and reconstruct recorded streaming payloads."""
from copy import deepcopy

from ..content import model_input, model_output
from ..integrations import gemini_cli
from . import NETWORK, _data, _event, references
from .clock import NETWORK_LEAD, clock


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


def network_models(index, *, lead=NETWORK_LEAD):
    """Every model call the interceptor recorded, in the shape of a model record."""
    models = []
    for wire in wire_calls(index):
        records = index.groups[wire["id"]]
        request, response = _data(wire.get("_request")), _data(wire.get("_response"))
        answered = wire.get("_response") is not None
        stream = None if answered else wire_stream(records)
        # An answered call is its request and its response; the stream frames
        # between them repeat the response and are not cited one by one.
        cited = [wire["_request"], wire["_response"]] if answered else records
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
            "status": "error" if wire.get("status") == "failed" else "complete" if answered else "incomplete",
            "timestamp": wire.get("timestamp"), "ended_at": wire.get("ended"), "evidence": references(cited),
            "sources": [NETWORK], "clock": clock(wire.get("timestamp"), lead)})
        if collisions:
            models[-1]["ambiguous_tool_ids"] = collisions
    return models
