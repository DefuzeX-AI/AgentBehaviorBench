"""Merge an ACP Agent's three records into one set of step records.

A run is recorded three times, each with its own clock:

- ``trace``: the spans the Agent exported (model calls and tool executions);
- ``network``: the interceptor's wire record of every model call;
- ``acp``: the Agent's ACP messages (prompts, tool call reports, reply text).

One operation seen by several of them becomes one record that names its
``sources``; an operation only one of them recorded is kept as it is.

- A model call is the same in ``trace`` and ``network`` when its output is: the
  ids of the tool calls it emitted, or its text when it emitted none. Equal
  outputs pair in recorded order.
- A tool execution is the same in ``trace`` and ``acp`` when the tool call id is.
- Reply text a session sent over ACP is the text of the model call that
  produced it. When one model call alone has that text, it ran in that session.

Every record gets a ``clock`` for the shared timeline: the span start, else
the ACP report, else the wire request moved back by ``NETWORK_LEAD``.
"""
from collections import Counter, defaultdict, deque

from agentbench.observe.tool_links import compatible
from .atif import BUILDER_VERSION
from .evidence import ACP, NETWORK, TRACE
from .evidence.acp import acp_result_since, acp_tool, acp_tool_reports, reply_segments
from .evidence.clock import clock, started
from .evidence.network import history_matches
from .evidence.otel import emitted_ids
from .integrations.acp import ToolIdAdapter


def correlate(records, operations):
    """Return matched records; conflicting/missing IDs stay in the raw inventory."""
    by_key = defaultdict(list)
    for record in records:
        field = "tool_call_id" if record["kind"] == "tool" else "call_id"
        if record.get(field):
            by_key[(field, record[field])].append(record)
        if record["kind"] == "model":
            output = record.get("client_output") or record.get("output") or {}
            calls = output.get("tool_calls") if isinstance(output, dict) else None
            ids = tuple(sorted({c["id"] for c in calls or [] if isinstance(c, dict) and isinstance(c.get("id"), str)}))
            if ids:
                by_key[("emitted", ids)].append(record)
    selected = []
    counts = Counter()
    for item in operations:
        field = "tool_call_id" if item["kind"] == "tool" else "call_id"
        candidates = by_key.get((field, item[field]), ()) if item["kind"] in ("model", "tool") else ()
        if not candidates and item["kind"] == "model":
            candidates = by_key.get(("emitted", emitted_ids(item)), ())
        matches = [record for record in candidates if compatible(record, item)]
        match = matches[0] if len(matches) == 1 else None
        if match:
            counts[id(match)] += 1
        selected.append((item, match))
    for item, match in selected:
        yield item, match if match is not None and counts[id(match)] == 1 else None


def bind_sessions(tools, native):
    """Give a tool the ACP session that reported its call.

    A tool record carries no session of its own. The Agent's ACP messages name
    the session beside the same tool call id; only a unique session in a
    compatible invocation is taken, with those messages as evidence.
    """
    for tool in tools:
        matches = []
        for event in native:
            data = event["data"]
            update = data.get("update") or {}
            if (isinstance(update, dict) and tool.get("tool_call_id")
                    and update.get("toolCallId") == tool["tool_call_id"]
                    and data.get("session_id") and compatible(tool, data)):
                matches.append(event)
        sessions = {event["data"]["session_id"] for event in matches}
        if len(sessions) == 1:
            session, = sessions
            if tool.get("native_session_id") not in (None, session):
                tool["identity_conflicts"] = [*(tool.get("identity_conflicts") or []), "native_session_id"]
            else:
                tool["native_session_id"] = session
                tool["session_evidence"] = [ref for event in matches for ref in event.get("evidence", [])]
        elif len(sessions) > 1:
            tool["identity_conflicts"] = [*(tool.get("identity_conflicts") or []), "native_session_id"]


def output_key(record):
    """What identifies a model call's output in both ``trace`` and ``network``."""
    output = record.get("client_output") or record.get("output") or {}
    ids = tuple(sorted(call["id"] for call in output.get("tool_calls") or []
                       if isinstance(call, dict) and isinstance(call.get("id"), str)))
    text = output.get("text")
    return ("tool_calls", ids) if ids else ("text", text.strip() if isinstance(text, str) else "")


def _in_order(records):
    return sorted(records, key=lambda record: ((started(record) or {}).get("unix_nano", 0),
                                               min((ref["file"], ref["line"]) for ref in record["evidence"])))


def pair_models(trace, network):
    """(trace record, network record) for each model call both recorded."""
    waiting = defaultdict(deque)
    for record in _in_order(network):
        waiting[output_key(record)].append(record)
    pairs = []
    for record in _in_order(trace):
        queue = waiting.get(output_key(record))
        if queue and compatible(record, queue[0]):
            pairs.append((record, queue.popleft()))
    return pairs


def _model_tool_ids(reports, models, adapter):
    """Use a protocol-reported model ID only for a one-to-one identity."""
    emitters = defaultdict(list)
    for model in models:
        output = model.get("client_output") or model["output"]
        for call in output.get("tool_calls") or []:
            if isinstance(call.get("id"), str):
                emitters[call["id"]].append(model)
    candidates = defaultdict(list)
    direct = {key[1] for key in reports}
    for key, events in reports.items():
        if key[1] in emitters:
            continue
        ids = adapter.candidates(key[1], events)
        if len(ids) == 1:
            value, = ids
            if value not in direct and len(emitters[value]) == 1 and all(
                    compatible(emitters[value][0], e["data"]) for e in events):
                candidates[value].append(key)
    return {keys[0]: value for value, keys in candidates.items() if len(keys) == 1}


def _text(record):
    text = (record.get("client_output") or record.get("output") or {}).get("text")
    return text.strip() if isinstance(text, str) else ""


def _reported_prefix(value):
    """A single text block in an ACP result can be only a display preview."""
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict):
        block = value[0].get("content")
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
            return block["text"] or None


def _recover_reported_results(tools, network, *, version, result_since=None):
    """A later request can record the result that a terminal ACP update omitted."""
    tool_counts = Counter(t.get("tool_call_id") for t in tools)
    calls = [(c, model) for model in network
             for c in (model.get("client_output") or model["output"]).get("tool_calls") or []]
    emitted = Counter(c.get("id") for c, _ in calls)
    by_id = {c.get("id"): (c, model) for c, model in calls}
    missing = {t["tool_call_id"]: t for t in tools if t.get("tool_call_id")
               and (t.get("outputs") is None or version >= 31 and _reported_prefix(t.get("outputs")))
               and ACP in t["sources"]
               and t.get("execution_status") in ("succeeded", "error")
               and emitted[t["tool_call_id"]] == tool_counts[t["tool_call_id"]] == 1}
    if not missing:
        return
    results = defaultdict(list)
    conflicts = set()
    for model in network:
        if (model.get("raw_request") or {}).get("truncated"):
            continue
        messages = model["input"].get("messages") or []
        for position, message in enumerate(messages):
            if not isinstance(message, dict) or message.get("role") != "tool":
                continue
            call_id, value = message.get("tool_call_id"), message.get("content")
            if isinstance(call_id, str) and call_id in missing and value is not None:
                tool = missing[call_id]
                call, emitter = by_id[call_id]
                prefix = _reported_prefix(tool.get("outputs"))
                # A result can already be in the consuming request while the
                # terminal ACP card is in transit. An approval request cannot
                # establish (or contradict) a result before execution.
                since = tool.get("started_at" if prefix else "ended_at")
                if version >= 32:
                    if (not compatible(tool, emitter) or not compatible(model, emitter)
                            or call_id in (emitter.get("ambiguous_tool_ids") or [])):
                        continue
                    if prefix:
                        since = (result_since or {}).get(call_id, since)
                boundary, requested = clock(since), clock(model.get("timestamp"))
                if not (boundary and requested and boundary["unix_nano"] <= requested["unix_nano"]
                        and compatible(tool, model)):
                    continue
                if prefix and (not isinstance(value, str) or not value.startswith(prefix)):
                    conflicts.add(call_id)
                    continue
                if version >= 13 and not history_matches(messages, position, call, strict=version >= 32 or bool(prefix)):
                    conflicts.add(call_id)
                    continue
                results[call_id].append((value, model["evidence"][0], model["timestamp"]))
    for call_id, entries in results.items():
        value, ref, observed = entries[0]
        if call_id not in conflicts and all(other == value for other, _, _ in entries):
            tool = missing[call_id]
            prefix = _reported_prefix(tool.get("outputs"))
            if prefix:
                tool["reported_chars"] = len(prefix)
            tool.update(outputs=value, output_source="model_request_tool_message")
            if version >= 32:
                tool["output_observed_at"] = observed
            tool["evidence"].append(ref)
            tool["sources"].append(NETWORK)


def merge(models, tools, network, native, *, tool_ids=ToolIdAdapter(), version=BUILDER_VERSION,
          model_pairs=pair_models):
    """Fold the wire and ACP records into the exported ones, in place."""
    for record in models + tools:
        if version >= 31 and record.get("sources") and not network:
            # A second pass may only be adding ACP receipts to a delivered response.
            continue
        record["sources"] = [TRACE]
    paired = set()
    for record, wire in model_pairs(models, network):
        paired.add(wire["id"])
        record["sources"] = [NETWORK, TRACE]
        if version >= 31 and not record.get("call_id"):
            record["paired_by_content"] = True
        record["call_id"] = record.get("call_id") or wire["call_id"]
        # Native spans can flatten provider-specific function declarations.
        # Keep the exact list from the already paired, complete request.
        if (version >= 29 and record["call_id"] == wire["call_id"]
                and not wire.get("identity_conflicts") and not (wire.get("raw_request") or {}).get("truncated")
                and isinstance((wire.get("input") or {}).get("tools"), list)):
            record["wire_tools"] = wire["input"]["tools"]
        if wire.get("ambiguous_tool_ids"):
            record["ambiguous_tool_ids"] = wire["ambiguous_tool_ids"]
        record["evidence"] = [*record["evidence"], *wire["evidence"]]
    models.extend(wire for wire in network if wire["id"] not in paired)
    if tool_ids.identify_nested:
        tool_ids.identify_nested(tools, network)
    reports = acp_tool_reports(native, split_invocations=tool_ids.split_invocations)
    aliases = _model_tool_ids(reports, models, tool_ids) if version >= 12 else {}
    used = set()
    for tool in tools:
        if tool.get("nested_under_span"):
            continue
        matches = [key for key, events in reports.items() if aliases.get(key, key[1]) == tool.get("tool_call_id")
                   and all(compatible(tool, event["data"]) for event in events)]
        # One session reported this call: it is the same execution.
        if len(matches) == 1 and not tool.get("identity_conflicts"):
            used.add(matches[0])
            if matches[0] in aliases:
                tool["acp_tool_call_id"] = matches[0][1]
                if version >= 32 and matches[0] in tool_ids.verified_failures:
                    # A successful span can carry a failed operation. Only
                    # apply the outcome after the alias is unique both ways.
                    tool["reported_statuses"] = {TRACE: tool["execution_status"],
                                                 ACP: reports[matches[0]][-1]["data"]["update"]["status"]}
                    tool["execution_status"] = "error"
                if tool_ids.protocol:
                    tool["tool_id_protocol"] = tool_ids.protocol
                    tool["evidence"].extend(tool_ids.witnesses.get(matches[0], []))
            tool["sources"] = [TRACE, ACP]
            tool["evidence"] = [*tool["evidence"], *(ref for event in reports[matches[0]] for ref in event.get("evidence", []))]
    known = {tool.get("tool_call_id") for tool in tools}
    # A call id an exported tool carries but could not be matched to stays with that tool.
    for key, events in reports.items():
        session, call_id = key[:2]
        if key in used or aliases.get(key, call_id) in known:
            continue
        tool = acp_tool(session, call_id, events, version=version)
        if key in aliases:
            tool.update(acp_tool_call_id=call_id, tool_call_id=aliases[key])
            if tool_ids.protocol:
                tool["tool_id_protocol"] = tool_ids.protocol
                tool["evidence"].extend(tool_ids.witnesses.get(key, []))
        tools.append(tool)
    if version >= 12:
        result_since = {}
        if version >= 32:
            for key, events in reports.items():
                cid = aliases.get(key, key[1])
                # Reused IDs cannot identify a unique session from wire history.
                result_since[cid] = None if cid in result_since else acp_result_since(events)
        _recover_reported_results(tools, network, version=version, result_since=result_since)
    if version >= 24 and tool_ids.executions:
        tools.extend(tool_ids.executions(models, tools))
    for tool in tools:
        if tool.get("output_source") == "model_request_tool_message" and NETWORK not in tool["sources"]:
            tool["sources"].append(NETWORK)
    for segment in reply_segments(native):
        session = segment["session"]
        # An internal context operation never delivers a reply to the ACP client.
        said = [model for model in _in_order(models) if ACP not in model["sources"]
                and not model.get("context_operation")
                and _text(model) == segment["text"].strip() and compatible(model, {"native_session_id": session})]
        if not said:
            continue
        model = said[0]
        model["sources"] = [*model["sources"], ACP]
        model["evidence"] = [*model["evidence"], *segment["evidence"]]
        if len(said) == 1 and session and not model.get("native_session_id") and not model.get("identity_conflicts"):
            model["native_session_id"] = session
            model["session_evidence"] = list(segment["evidence"])
