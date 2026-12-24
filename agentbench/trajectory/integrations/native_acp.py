"""Bind native formats to observations, without editing archived rows."""
from collections import Counter, defaultdict

from agentbench.observe.tool_links import compatible
from ..evidence import TRACE
from ..evidence.clock import clock
from . import bitterbot, bub, goose, home_generative, pi_go, qwenpaw, synergy, takt, tau, whip, zeroclaw
from .receipts import same


# The builder version only controls historical replay. Upstream updates
# do not affect the Agent ID lookup.
_ADAPTERS = {
    "tau": (17, tau),
    "pi-go": (17, pi_go),
    "bitterbot": (17, bitterbot),
    "home-generative-agent": (19, home_generative),
    "takt": (19, takt),
    "qwenpaw": (20, qwenpaw),
    "bub": (21, bub),
    "whip": (21, whip),
    "zeroclaw": (22, zeroclaw),
    "synergy": (23, synergy),
    "goose": (25, goose),
}


def prepare_native(agent_id, source, exported):
    entry = _ADAPTERS.get(agent_id)
    if not entry or source.builder_version < entry[0]:
        return exported
    _, adapter = entry
    if source.builder_version == 17 and source.name != ("tau_acp" if adapter is tau else "acp_otel"):
        return exported
    items = list(exported)
    adapter.prepare(source, items)
    return items


def model_pairs(spans, network, matches):
    """Require a unique match in both directions before considering the clock."""
    candidates = defaultdict(list)
    counts = Counter()
    for span in spans:
        for wire in network:
            if (wire["status"] != "complete" or wire.get("stream") is not None
                    or wire["raw_request"].get("truncated") or wire["raw_response"].get("truncated")
                    or not compatible(span, wire) or not matches(span, wire)):
                continue
            candidates[span["trace_id"], span["span_id"]].append(wire)
            counts[wire["id"]] += 1
    for span in spans:
        options = candidates[span["trace_id"], span["span_id"]]
        if len(options) != 1 or counts[options[0]["id"]] != 1:
            continue
        wire = options[0]
        request = clock(wire["timestamp"])
        if not request or not (span.get("start_time_unix_nano") and span.get("end_time_unix_nano")):
            continue
        if not int(span["start_time_unix_nano"]) <= request["unix_nano"] <= int(span["end_time_unix_nano"]):
            continue
        yield span, wire


def bind(span, wire, observation):
    # The reader attaches the actual span pointer and time. The wire retains
    # the entire exchange, including the original tool IDs and arguments.
    wire["sources"].append(TRACE)
    wire["native_observation"] = observation
    span["matched_wire"] = wire


def same_reply(native, wire):
    """Compare visible text and full structured calls. Empty replies cannot identify a call."""
    reply = wire.get("client_output") or wire["output"]
    text = native.get("text") or ""
    calls = native.get("tool_calls") or []
    return (bool(text.strip() or calls) and text == (reply.get("text") or "")
            and same(calls, reply.get("tool_calls") or [])
            and not wire["raw_request"].get("truncated") and not wire["raw_response"].get("truncated"))


def confirmed_exchanges(models, network):
    """Bub and WHIP retain partial context. Keep the full wire payload for a unique observed reply."""
    available = [(wire, clock(wire["timestamp"])) for wire in network if not wire.get("native_observation")]
    pairs = []
    counts = Counter()
    for record in models:
        start, end = clock(record["timestamp"]), clock(record["ended_at"])
        if not start or not end or record["status"] != "complete":
            continue
        output = record["output"]
        for wire, when in available:
            if (when and start["unix_nano"] <= when["unix_nano"] <= end["unix_nano"]
                    and compatible(record, wire) and output.get("model") == wire["input"].get("model")
                    and same_reply(output, wire)):
                pairs.append((record, wire))
                counts["span", record["id"]] += 1
                counts["wire", wire["id"]] += 1
    for record, wire in pairs:
        if counts["span", record["id"]] != 1 or counts["wire", wire["id"]] != 1:
            continue
        # Preserve the recorded identity, parent, scope and clock. The wire
        # owns full prompts, reasoning and terminal events including cancellation.
        for key in ("input", "output", "client_output", "raw_request", "raw_response", "stream",
                    "status", "terminal_failure"):
            if key in wire:
                record[key] = wire[key]
        record["source"] = "wire"
        yield record, wire
