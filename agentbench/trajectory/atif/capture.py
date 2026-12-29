"""Project confirmed gateway deliveries onto model records from the selected source."""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone

from agentbench.observe.store import json_value
from agentbench.observe.tool_links import SCOPE_KEYS, compatible
from agentbench.trajectory.content import model_input, model_output
from agentbench.trajectory.evidence import NETWORK, TRACE
from agentbench.trajectory.evidence.clock import clock
from agentbench.trajectory.integrations.gemini_cli import _gemini_candidate, client_output
from .contracts import Checkpoint, stable_id, text
from .model_context import delta, visible
from .slim import iter_pointers
from .tool_sets import ToolSets


def intervention_time():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def annotate_intervention(step, *, intervention_id, original_response, judge,
                          original_source, response_source, revised_response, timestamp=None):
    """Record an intervention on the *delivered* step, never on its rejected draft.

    Only a caller with actual intervention evidence should use this. A different
    provider envelope, e.g. on protocol conversion, is not an intervention.
    """
    if step.get("source") != "agent":
        raise ValueError("An intervention needs a delivered agent step")
    if not isinstance(intervention_id, str) or not intervention_id.strip():
        raise ValueError("Missing intervention ID")
    # Empty content can itself be the reason for a correction.
    if not isinstance(original_response, dict) or not ("message" in original_response
                                                       or original_response.get("tool_calls")):
        raise ValueError("Missing original response")
    if not isinstance(judge, dict) or not all(judge.get(k) for k in ("root_cause", "error_type", "feedback")):
        raise ValueError("An intervention requires the reported problem and feedback")
    if original_source not in ("live", "replay") or response_source not in ("live", "replay"):
        raise ValueError("Unknown response source")
    abb = step.setdefault("extra", {}).setdefault("abb", {})
    abb.setdefault("capture", []).append({
        "timestamp": timestamp,
        "original_response": deepcopy(original_response),
        "judge": deepcopy(judge),
        "revised_response": deepcopy(revised_response),
    })


def attach_interventions(document, interventions, line_calls=None):
    """Use a unique call identity, never a step number or a timing guess.

    The live document carries call IDs. The stored document can instead cite
    the exact request/response lines. Multiple possible matches remain unlinked.
    """
    if not interventions:
        return []
    matches = {key: [] for key in interventions}
    pending = [document]
    while pending:
        node = pending.pop()
        pending.extend(node.get("subagent_trajectories") or ())
        for step in node.get("steps", []):
            if step.get("source") != "agent" or not step.get("llm_call_count"):
                continue
            abb = (step.get("extra") or {}).get("abb") or {}
            ids = {abb.get("call_id")}
            if line_calls:
                ids.update(line_calls.get(ref.get("line")) for ref in iter_pointers(abb.get("evidence") or ())
                           if ref.get("file") in ("logs/network.jsonl", "network.jsonl"))
            ids.discard(None)
            if len(ids) == 1:
                key = ids.pop()
                if key in matches:
                    matches[key].append(step)
    missing = []
    for key, steps in matches.items():
        if len(steps) != 1:
            missing.append(key)
        else:
            step = steps[0]
            records = interventions[key]
            if not records:
                continue
            abb = step.setdefault("extra", {}).setdefault("abb", {})
            abb.setdefault("call_id", key)
            # Reattaching a snapshot must not duplicate an earlier revision.
            abb.pop("capture", None)
            for record in records:
                annotate_intervention(step, **record)
    return missing


def _string(value):
    return value if isinstance(value, str) and value else None


def _scope(data):
    return {key: data[key] for key in SCOPE_KEYS if _string(data.get(key))}


def _message_parts(message):
    """Unwrap tool results in place so their original message index survives."""
    if message.get("type") == "function_call_output":
        yield {"role": "tool", "tool_call_id": message.get("call_id"), "content": message.get("output")}
        return
    role = message.get("role", "user" if "parts" in message else None)
    content = message.get("content", message.get("parts"))
    if role not in ("user", "system", "developer") or not isinstance(content, list):
        yield message
        return
    blocks = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "tool_result":
            cid, result = block.get("tool_use_id"), block.get("content")
        elif isinstance(block.get("functionResponse"), dict):
            response = block["functionResponse"]
            cid, result = response.get("id"), response.get("response")
        else:
            if "parts" in message and not block.get("thought") and "text" in block:
                block = {"type": "text", "text": block["text"]}
            blocks.append(block)
            continue
        if blocks:
            yield {"role": role, "content": blocks}
            blocks = []
        yield {"role": "tool", "tool_call_id": cid, "content": result}
    if blocks:
        yield {"role": role, "content": blocks}


def _inputs(payload, seen):
    request = model_input(payload)
    messages = request.get("messages", request.get("input", payload.get("contents")))
    if isinstance(messages, str):
        messages = [{"role": "user", "content": messages}]
    system = payload.get("systemInstruction")
    if isinstance(system, dict) and isinstance(system.get("parts"), list):
        request["system"] = [{"type": "text", "text": part["text"]} for part in system["parts"]
                             if isinstance(part, dict) and "text" in part and not part.get("thought")]
    yield from delta({**request, "messages": []}, seen)
    for index, message in enumerate(messages if isinstance(messages, list) else []):
        if isinstance(message, dict):
            for item in delta({"messages": _message_parts(message)}, seen):
                yield {**item, "message_index": index}


@dataclass
class _Reply:
    source: str
    output: dict = field(default_factory=dict)
    error: str | None = None
    incomplete: bool = False
    # The reply itself ended without a terminal marker. Recording limits,
    # undecodable bodies and delivery gaps leave this unset.
    unfinished: bool = False
    # The gateway recorded sending at least part of a body to the Agent.
    sent: bool = True


def _recorded_output(wire):
    """What the interceptor saw of one reply, complete or not, from the shared wire decoder."""
    output = wire and (wire.get("client_output") or wire.get("output"))
    if not isinstance(output, dict) or "raw" in output:
        return None
    if not (output.get("text") or output.get("reasoning") or output.get("tool_calls")):
        return None
    output = {key: output.get(key) for key in
              ("text", "reasoning", "reasoning_source", "tool_calls", "finish_reason", "usage", "model")}
    output["text"] = visible(output["text"] or "")
    output["tool_calls"] = output["tool_calls"] or []
    return output


def _valid_call(call):
    return bool(_string(call.get("id")) and _string(call.get("name")) and isinstance(call.get("arguments"), dict))


def _held_reply(info, output, reason):
    """A recorded reply that is not a step, kept whole beside the timeline."""
    return {**{key: info[key] for key in ("call_id", "event_id", "timestamp", "ended_at", "model_name")
               if info.get(key) is not None},
            "evidence": list(info["evidence"]), "reason": reason, "message": output["text"],
            **{key: output[key] for key in ("reasoning", "finish_reason") if output.get(key)},
            **({"tool_calls": output["tool_calls"]} if output["tool_calls"] else {})}


def _request_data(data):
    return {k: v for k, v in data.items()
            if k not in ("raw_body", "source_payload", "source_raw_body")}


def _native_output(payload, events):
    """Client formats the interceptor can produce beyond model_output's wire formats."""
    frames = events or [payload]
    if any("candidates" in frame for frame in frames):
        # Google returns one candidate, split into parts for SSE and gRPC/REST arrays.
        parts, finish, usage, model = [], None, {}, None
        for frame in frames:
            usage = frame.get("usageMetadata") or usage
            model = frame.get("modelVersion") or model
            for candidate in frame.get("candidates", []):
                if candidate.get("index", 0) == 0:
                    parts.extend(candidate.get("content", {}).get("parts", []))
                    finish = candidate.get("finishReason") or finish
        output = _gemini_candidate({"content": {"parts": parts}, "finishReason": finish}, {})
        return {**output, "model": model, "usage": {"prompt_tokens": usage.get("promptTokenCount"),
                                                  "completion_tokens": usage.get("candidatesTokenCount")}}
    if frames[-1].get("done") is True:  # Ollama generate and chat.
        last = frames[-1]
        message = "".join(item.get("response") or item.get("message", {}).get("content", "") for item in frames)
        return {"text": message, "reasoning": None, "tool_calls": [], "model": last.get("model"),
                "finish_reason": last.get("done_reason") or "done",
                "usage": {"prompt_tokens": last.get("prompt_eval_count"), "completion_tokens": last.get("eval_count")}}
    if payload.get("role") == "assistant" and not isinstance(payload.get("content"), list):
        payload = {"choices": [{"message": payload}], "model": payload.get("model"), "usage": payload.get("usage")}
    return model_output(payload)


def _reply(data, agent_id, mode):
    """Decode only terminal responses. Per-chunk events are never answers."""
    client = data.get("client_payload")
    payload = client if client is not None else data.get("payload")
    source = "client" if client is not None else "wire"
    status = data.get("status")
    if type(status) is int and not 200 <= status < 300:
        return _Reply(source, error="http_error")
    if data.get("grpc_status") not in (None, 0, "0"):
        return _Reply(source, error="grpc_error")
    if (data.get("complete") is False or data.get("truncated") or data.get("gap")
            or data.get("client_closed_early") or payload is None):
        return _Reply(source, incomplete=True)
    if isinstance(payload, list):
        payload = {"events": payload}
    if not isinstance(payload, dict):
        return _Reply(source, incomplete=True)
    events = payload.get("events") or []
    if not isinstance(events, list) or any(not isinstance(item, dict) for item in events):
        return _Reply(source, incomplete=True)
    for item in [payload, *events, *(e["response"] for e in events if isinstance(e.get("response"), dict))]:
        if item.get("error") or item.get("type") in ("error", "response.failed") or item.get("status") == "failed":
            return _Reply(source, error="provider_error")
        if (item.get("type") in ("response.incomplete", "response.cancelled")
                or item.get("status") in ("incomplete", "cancelled")):
            return _Reply(source, incomplete=True, unfinished=True)
    if ("output" in payload and payload.get("status") not in (None, "completed")
            or payload.get("done") is False):
        return _Reply(source, incomplete=True, unfinished=True)
    try:
        output = _native_output(payload, events)
        # Follow the same verified client-side ID convention as the offline reader.
        # Keep the full, unmodified client representation in the response artifact.
        if output.get("tool_calls"):
            projected = client_output({"agent_id": agent_id, "mode": mode, "payload": payload}, output)
            if projected:
                output["tool_calls"] = projected["tool_calls"]
    except (AttributeError, TypeError, ValueError, KeyError, IndexError):
        return _Reply(source, incomplete=True)
    if events:
        if any("choices" in item or "candidates" in item or "done" in item for item in events):
            complete = bool(output.get("finish_reason"))
        else:
            complete = any(item.get("type") in ("message_stop", "response.completed") for item in events)
        if not complete:
            return _Reply(source, incomplete=True, unfinished=True)
    if "raw" in output or not (output["text"] or output["reasoning"] or output["tool_calls"]):
        return _Reply(source, incomplete=True)
    if client is not None and isinstance(data.get("payload"), dict):
        try:
            provider = model_output(data["payload"])
        except (AttributeError, TypeError, ValueError, KeyError, IndexError):
            provider = {}
        for name in ("model", "usage"):
            output[name] = provider.get(name) or output.get(name)
    output["text"] = visible(output["text"])
    return _Reply(source, output)


@dataclass
class _Call:
    info: dict
    request: dict | None = None
    response: dict = field(default_factory=dict)
    scope: dict = field(default_factory=dict)
    wire: _Reply | None = None
    client: _Reply | None = None
    error: str | None = None
    # A record conflict or a recording failure says nothing about how the reply ended.
    unreliable: bool = False

    def record(self, root, require_client, wire=None, keep=False, live=False):
        """The model record of a reply that is a step, else None.

        This is the only place that decides what a recorded reply becomes. With
        ``keep``, a reply the model side cut short is a labelled step when the
        Agent was sent part of it, a tool call that ATIF cannot hold stays on
        its step in the recorded form, and every other recorded reply is kept
        whole under ``unconfirmed_replies``. ``wire`` is the interceptor's own
        record of the call from the shared wire decoder.
        """
        reply = self.client or (None if require_client else self.wire)
        error = self.error or (reply and reply.error) or (self.wire and self.wire.error)
        info = {**self.info, "evidence": list(self.info["evidence"])}
        cid = info["call_id"]
        partial = _recorded_output(wire) if keep else None
        # A complete upstream reply followed by a failure was lost on delivery.
        upstream_complete = self.wire is not None and not self.wire.incomplete and not self.wire.error
        cut = (bool(error) and not self.unreliable or bool(self.wire and self.wire.unfinished)
               or bool(reply and reply.unfinished))
        sent = self.client is not None and self.client.sent if require_client else True
        abnormal = bool(error) or reply is None or reply.incomplete
        interrupted = abnormal and partial is not None and cut and not upstream_complete and sent
        if error:
            if not interrupted:
                root.setdefault("failed_requests", []).append({**info, "error_code": error})
                root["issues"].append({"code": "failed_model_request", "call_id": cid, "message": error})
                if partial is not None:
                    root.setdefault("unconfirmed_replies", []).append(_held_reply(info, partial, error))
                return
        elif reply is None or reply.incomplete:
            if not interrupted:
                status = "pending" if reply is None else "incomplete"
                root["pending_requests"].append({**info, "status": status})
                if reply:
                    root["issues"].append({"code": "incomplete_model_response", "call_id": cid,
                                           "message": "No complete assistant message was observed."})
                # A stream that is still open in a live snapshot is not a reply yet.
                if partial is not None and not (live and reply is None and wire.get("status") == "incomplete"):
                    reason = "no_client_response" if reply is None else f"incomplete_{reply.source}_response"
                    root.setdefault("unconfirmed_replies", []).append(_held_reply(info, partial, reason))
                return

        output = partial if interrupted else reply.output
        provider = (wire.get("output") or {}) if interrupted else self.wire.output if self.wire else {}
        calls, malformed = [], []
        for call in output["tool_calls"]:
            if not _valid_call(call):
                root["issues"].append({"code": "incomplete_tool_call", "call_id": cid,
                                       "message": "Tool call lacks a valid ID, function name or argument object."})
                if keep:
                    malformed.append(call)
                continue
            calls.append(call)
        message = output["text"]
        reasoning = _string(output["reasoning"])
        if not (message or reasoning or calls or malformed):
            root["pending_requests"].append({**info, "status": "incomplete"})
            return
        request_model = info.pop("model_name", None)
        info["response_evidence"] = "wire" if interrupted else reply.source
        if malformed:
            info["malformed_tool_calls"] = malformed
        if interrupted:
            info["reply_status"] = "interrupted"
            if error:
                info["error_code"] = error
            root["issues"].append({"code": "interrupted_model_response", "call_id": cid,
                                   "message": error or "The reply ended without a terminal marker."})
        if _string(output["finish_reason"]):
            info["finish_reason"] = output["finish_reason"]
        counts = Counter(c["id"] for c in calls)
        model = _string(provider.get("model")) or _string(output["model"]) or request_model
        if output.get("reasoning_source"):
            info["reasoning_source"] = output["reasoning_source"]
        value = {**output, "model": model, "usage": provider.get("usage") or output.get("usage"),
                 "reasoning": reasoning, "tool_calls": calls}
        request = model_input(self.request.get("payload") or {}) if not self.request.get("truncated") else {}
        status = "complete" if not interrupted else "error" if error else "incomplete"
        failure = {"terminal_failure": wire["terminal_failure"]} if interrupted and wire.get("terminal_failure") else {}
        return {**self.scope, **failure, "id": info["event_id"], "call_id": cid, "kind": "model", "source": "wire",
                "sources": [NETWORK], "status": status, "span": None, "error": None, "stream": None,
                "input": request, "delivery_input": request, "timestamp": info.pop("timestamp", None),
                "ended_at": info.get("ended_at"), "output": value, "client_output": value, "framework_output": None,
                "raw_request": self.request, "raw_response": self.response,
                "evidence": info["evidence"], "delivery": info,
                "ambiguous_tool_ids": [key for key, n in counts.items() if n > 1]}

    def observe(self, name, data, timestamp, refs, agent_id, metadata, memo):
        info = self.info
        if not compatible(self.scope, data):
            self.error, self.unreliable = "conflicting_request_identity", True
        self.scope.update(_scope(data))
        info["evidence"].extend(refs)
        if name == "llm_request":
            if self.request is not None:
                self.error, self.unreliable = "duplicate_request", True
            else:
                if "request" not in memo:
                    memo["request"] = _request_data(data)
                self.request = memo["request"]
        elif (name == "client_response" and self.client) or (name == "llm_response" and self.wire):
            self.error, self.unreliable = "duplicate_response", True
        # A terminal model error does not make the delivery receipt after it a conflict.
        if self.unreliable:
            metadata["issues"].append({"code": self.error, "call_id": info["call_id"],
                                       "message": "Conflicting records for the same request."})
            return
        if name == "llm_request":
            return True
        if timestamp:
            info["ended_at"] = timestamp
        if _string(data.get("model")):
            info.setdefault("model_name", data["model"])
        if type(data.get("status")) is int:
            info["http_status"] = data["status"]
        if data.get("streaming"):
            info["streaming"] = True
        if _string(data.get("gap")):
            info["gap"] = data["gap"]
        if name in ("llm_error", "observation_error"):
            self.error = _string(data.get("error_code")) or name
            if name == "observation_error":
                self.unreliable = True
                metadata["issues"].append({"code": name, "call_id": info["call_id"], "message": self.error})
        elif name in ("client_response", "llm_response"):
            client = name == "client_response"
            mode = info.get("mode") if client else data.get("mode") or info.get("mode")
            if memo.get("context") != (agent_id, mode):
                memo["reply"] = (_Reply("client", incomplete=True, sent=data.get("client_payload") is not None
                                        or bool(data.get("body")))
                                 if client and data.get("complete") is not True else _reply(data, agent_id, mode))
                memo["context"] = (agent_id, mode)
            if client:
                self.client = memo["reply"]
            else:
                self.response = {k: v for k, v in data.items() if k not in ("raw_body", "source_raw_body")}
                self.wire = memo["reply"]


def _request(call, timestamp, refs, run_id, seen, tools, metadata):
    """Place system context and reserve a request slot before later turns or replies."""
    data, info = call.request, call.info
    payload = data.get("payload")
    if not isinstance(payload, dict) or data.get("truncated"):
        metadata["issues"].append({"code": "incomplete_model_request", "call_id": info["call_id"],
                                   "message": "Request body is missing or truncated."})
        payload = {}
    info["sources"] = [NETWORK]
    if timestamp:
        info["timestamp"] = timestamp
    if name := _string(data.get("model")) or _string(payload.get("model")):
        info["model_name"] = name
    if payload.get("stream") is True:
        info["streaming"] = True
    for key in ("provider", "framework_span_id", "mode", "route_id"):
        if _string(data.get(key)):
            info[key] = data[key]
    tools.attach(info, payload.get("tools"))
    additions = []
    for item in _inputs(payload, seen):
        if item["role"] in ("system", "developer"):
            context = {"event_id": stable_id(run_id, "system", info["call_id"], item),
                       "role": item["role"], "evidence": refs, "call_id": info["call_id"]}
            yield {"source": "system", "message": item["content"], "timestamp": timestamp, "extra": {"abb": context}}
        else:
            additions.append(item)
    if additions:
        info["model_input_delta"] = additions
    yield call


def _output_key(record):
    """Use the full, typed tool identity. A shared tool ID alone proves nothing."""
    output = record.get("client_output") or record.get("framework_output") or record["output"]
    calls = output.get("tool_calls") or []
    if calls:
        if any(not (_string(c.get("id")) and _string(c.get("name")) and isinstance(c.get("arguments"), dict))
               for c in calls) or len({c["id"] for c in calls}) != len(calls):
            return None
        return "tools", tuple(sorted(stable_id(c["id"], c["name"], c["arguments"]) for c in calls))
    body = visible(output.get("text"))
    return ("text", body) if body.strip() else None


def _merge_record(delivered, native):
    """Retain the source record's place in the graph and the observed client message."""
    info = delivered["delivery"]
    original = native.get("framework_output") or native["output"]
    output = delivered["output"]
    refs = {(ref["file"], ref.get("line")): ref for ref in delivered["evidence"]}
    refs.update({(ref["file"], ref.get("line")): ref for ref in native["evidence"]})
    info["evidence"] = [{"file": file, "line": line} for file, line in refs]
    sources = native.get("sources") or ([TRACE] if native.get("source") != "wire" else [])
    info["sources"] = list(dict.fromkeys([NETWORK, *sources]))
    if TRACE in info["sources"]:
        info["native_record_id"] = native["id"]
        # An empty Agent-side message alongside a delivered tool call is meaningful.
        if original.get("text") is not None and original["text"] != output["text"]:
            info["native_message"] = visible(original.get("text"))
        if original.get("tool_calls") != output["tool_calls"]:
            info["native_tool_calls_differ"] = True
    if not output.get("usage") and original.get("usage"):
        output["usage"] = original["usage"]
        info["usage_source"] = native.get("source")
    if not output.get("model"):
        output["model"] = original.get("model")
    merged = {**delivered, **native, **_scope(delivered),
              "delivery": info, "delivery_input": delivered["input"], "call_id": delivered["call_id"],
              "sources": info["sources"],
              "evidence": list(refs.values()), "output": output, "client_output": output,
              "native_output": original, "status": "complete",
              "ambiguous_tool_ids": list(dict.fromkeys([*delivered["ambiguous_tool_ids"],
                                                       *native.get("ambiguous_tool_ids", [])]))}
    for key in ("raw_request", "raw_response", "timestamp", "ended_at"):
        if not merged.get(key):
            merged[key] = delivered[key]
    return merged


def _assign(models, native, metadata, keep=False):
    """Require a unique compatible match in both directions, independent of order."""
    by_id, by_output = defaultdict(list), defaultdict(list)
    for record in native:
        if record.get("call_id") and not record.get("paired_by_content"):
            by_id[record["call_id"]].append(record)
        elif key := _output_key(record):
            by_output[key].append(record)
    candidates, counts = {}, Counter()
    for model in models:
        cid = model["call_id"]
        possible = by_id.get(cid) or by_output.get(_output_key(model), [])
        matches = [record for record in possible if compatible(model, record)]
        candidates[cid] = matches
        counts.update(record["id"] for record in matches)
        if possible and not matches:
            metadata["issues"].append({"code": "conflicting_model_scope", "call_id": cid,
                                       "message": "Model records have contradictory scope."})
    assigned = set()
    for index, model in enumerate(models):
        cid = model["call_id"]
        matches = candidates[cid]
        if (len(matches) == 1 and counts[matches[0]["id"]] == 1
                and matches[0].get("call_id") in (None, cid)):
            assigned.add(matches[0]["id"])
            models[index] = _merge_record(model, matches[0])
        elif matches:
            metadata["issues"].append({"code": "ambiguous_model_delivery", "call_id": cid,
                                       "message": "Delivery has no unique native model attribution."})
    for record in native:
        if record["id"] in assigned or record.get("source") == "wire":
            continue
        entry = {key: record[key] for key in ("id", "source", "call_id", "paired_by_content", "span", "status",
                                              "evidence", *SCOPE_KEYS)
                 if record.get(key) is not None}
        if keep and (output := _recorded_output({"output": record.get("framework_output") or record.get("output")})):
            # No delivery could be paired with this record. It may repeat a delivered step.
            entry.update(message=output["text"], **{key: output[key] for key in ("reasoning", "tool_calls", "model")
                                                    if output.get(key)})
        metadata.setdefault("unassigned_native_models", []).append(entry)


def apply_delivery(bundle, events, turns, *, require_client=True, decoded=None, wire=None):
    """Overlay only confirmed replies on this prefix of the source's evidence.

    A turn's offset counts preceding network and delivery events. Request order,
    not completion order, fixes the timeline even for concurrent calls. ``wire``
    maps each call ID to the interceptor's record of it. Given the mapping, no
    recorded reply is left out of the document (see ``_Call.record``).
    """
    run_id, agent_id = bundle.run["run_id"], bundle.run.get("agent_id")
    metadata = {"pending_requests": [], "issues": []}
    sessions = {sid for event in bundle.native_events
                if (sid := _string((event.get("data") or {}).get("session_id")))}
    tools, seen, calls, slots = ToolSets(), set(), {}, []
    boundaries = defaultdict(list)
    for number, value, offset in turns:
        boundaries[offset].append((number, value))
    for pos in range(len(events) + 1):
        for number, value in boundaries.get(pos, []):
            message = text(json_value(value))
            seen.add(("user", None, message))
            info = {"event_id": stable_id(run_id, "turn", number), "turn": number,
                    "evidence": [{"file": f"steps/{number:04d}/input.json", "line": None}]}
            slots.append({"source": "user", "message": message, "extra": {"abb": info}})
        if pos == len(events):
            break
        entry = events[pos]
        row, file, line = entry["raw"], entry["file"], entry.get("line")
        name, data = row.get("event"), row.get("data")
        if not isinstance(data, dict) or name not in (
                "llm_request", "llm_response", "client_response", "llm_error", "observation_error"):
            continue
        if (row.get("run_id") not in (None, run_id) or data.get("run_id") not in (None, run_id)
                or data.get("agent_id") not in (None, agent_id)):
            continue
        stored = (line is not None or file.endswith(".json")) and data.get("gap") != "storage_failed"
        refs = [{"file": file, "line": line}] if stored else []
        cid = _string(data.get("call_id"))
        if not cid:
            metadata["issues"].append({"code": "missing_call_id", "evidence": refs, "message": "No call ID."})
            continue
        if cid not in calls:
            scope = {key: bundle.run[key] for key in ("run_id", "case_id", "attempt_id") if bundle.run.get(key)}
            calls[cid] = _Call({"event_id": stable_id(run_id, "model", cid), "call_id": cid, "evidence": []},
                               scope=scope)
        call = calls[cid]
        timestamp = row.get("timestamp") if clock(row.get("timestamp")) else None
        # Cache parsing alone. Re-evaluate duplicate IDs, scope, readiness and
        # native matches against all evidence visible at this checkpoint.
        memo = decoded.setdefault(pos, {}) if decoded is not None else {}
        if call.observe(name, data, timestamp, refs, agent_id, metadata, memo):
            slots.extend(_request(call, timestamp, refs, run_id, seen, tools, metadata))
    if tools.values:
        metadata["tool_sets"] = tools.values
    for cid, call in calls.items():
        if sid := call.scope.get("native_session_id"):
            sessions.add(sid)
        if call.request is None:
            metadata["issues"].append({"code": "missing_model_request", "call_id": cid,
                                       "message": call.error or "No matching request.", "evidence": call.info["evidence"]})
    keep = wire is not None
    models = [model for slot in slots if isinstance(slot, _Call)
              and (model := slot.record(metadata, require_client, (wire or {}).get(slot.info["call_id"]), keep,
                                        bundle.streaming))]
    _assign(models, bundle.models, metadata, keep)
    ids = {model["call_id"]: model["id"] for model in models}
    timeline = [item if isinstance(item, dict) else ids[item.info["call_id"]] for item in slots
                if isinstance(item, dict) or item.info["call_id"] in ids]
    bundle.models = models
    bundle.delivery = Checkpoint(timeline, metadata, sessions)
