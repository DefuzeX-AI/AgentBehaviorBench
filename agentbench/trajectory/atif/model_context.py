"""Project new model-visible text without inferring execution or user turns."""
from collections import Counter
import json
import re

from agentbench.observe.tool_links import compatible
from agentbench.trajectory.evidence import ACP
from agentbench.trajectory.evidence.acp import acp_tool_reports
from agentbench.trajectory.evidence.network import history_call, history_matches


_INLINE = re.compile(r"data:[^,\s]{1,160};base64,[A-Za-z0-9+/=_-]+", re.I)


def visible(value):
    """Keep text blocks, never copy image payloads, private reasoning or transport metadata."""
    if isinstance(value, list):
        blocks = [b["text"] for b in value if isinstance(b, dict)
                  and b.get("type") in ("input_text", "text", "output_text") and isinstance(b.get("text"), str)]
        value = "\n".join(blocks)
    if isinstance(value, dict):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True)
    if isinstance(value, str):
        return _INLINE.sub("[inline media omitted]", value)
    return ""


def delta(request, seen):
    """First occurrence of each (role, tool ID, visible text) in this execution.

    A changed representation, including a context-saving placeholder, is a
    different input. Its position refers to this request, not the full trace.
    """
    messages = request.get("messages") or []
    for key in ("system", "instructions"):
        body = visible(request.get(key))
        if body and ("system", None, body) not in seen:
            seen.add(("system", None, body))
            yield {"role": "system", "field": key, "content": body}
    for pos, message in enumerate(messages):
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role not in ("user", "system", "developer", "tool"):
            continue
        cid = message.get("tool_call_id") if role == "tool" else None
        if not isinstance(cid, str):
            cid = None
        body = visible(message.get("content"))
        key = (role, cid, body)
        if body and key not in seen:
            seen.add(key)
            entry = {"role": role, "message_index": pos, "content": body}
            if cid:
                entry["tool_call_id"] = cid
            yield entry


def _matches_request(request, entry, emitted):
    """Require the exact preceding assistant call in the receiving request."""
    pos = entry.get("message_index")
    items = request.get("messages", request.get("input"))
    if not isinstance(items, list) or type(pos) is not int or not 0 <= pos < len(items):
        return False
    item = items[pos]
    if not isinstance(item, dict):
        return False
    if "messages" in request:
        return (item.get("role") == "tool" and item.get("tool_call_id") == emitted["id"]
                and history_matches(items, pos, emitted, strict=True))
    if item.get("type") != "function_call_output" or item.get("call_id") != emitted["id"]:
        return False
    from agentbench.trajectory.content import model_output
    from .contracts import stable_id
    matches = [(i, m) for i, m in enumerate(items) if isinstance(m, dict)
               and m.get("type") == "function_call" and m.get("call_id") == emitted["id"]]
    if len(matches) != 1 or matches[0][0] >= pos:
        return False
    return stable_id(model_output({"output": [matches[0][1]]})["tool_calls"]) == stable_id([emitted])


def _unique_keys(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("Ambiguous historical arguments")
    return value


def _added_keys(request, entry, emitted):
    """Only top-level additions can qualify. JSON preserves numeric and boolean distinctions."""
    messages = request.get("messages")
    pos, cid = entry.get("message_index"), emitted["id"]
    if (not isinstance(messages, list) or type(pos) is not int or not emitted["arguments"]
            or [i for i, m in enumerate(messages) if isinstance(m, dict) and m.get("role") == "tool"
                and m.get("tool_call_id") == cid] != [pos]
            or visible(messages[pos].get("content")) != entry.get("content")):
        return None
    raw = history_call(messages, pos, emitted)
    if raw is None:
        return None
    original, args = emitted["arguments"], raw["function"].get("arguments")
    try:
        if isinstance(args, str):
            args = json.loads(args, object_pairs_hook=_unique_keys)
        if not isinstance(args, dict) or not original.keys() < args.keys():
            return None
        unchanged = {k: args[k] for k in original}
        if json.dumps(unchanged, sort_keys=True, allow_nan=False) == json.dumps(original, sort_keys=True, allow_nan=False):
            return sorted(args.keys() - original.keys())
    except (TypeError, ValueError):
        return None


def _direct_receipt(bundle, origin, source, receiver, emitted):
    """The original call must already own one independently recorded ACP execution."""
    cid = emitted["id"]
    if (not compatible(source, receiver) or (receiver.get("raw_request") or {}).get("truncated")
            or cid in (source.get("ambiguous_tool_ids") or []) or not origin.observation):
        return False
    # A child execution can reuse an ID that is unique on the current timeline.
    emissions = (m.get("client_output") or m.get("framework_output") or m.get("output") or {}
                 for m in bundle.models)
    if sum(c.get("id") == cid for output in emissions for c in output.get("tool_calls") or []) != 1:
        return False
    observed = [r for r in origin.observation.results if r.source_call_id == cid]
    receipts = [t for t in bundle.tools if t.get("tool_call_id") == cid]
    if len(observed) != 1 or len(receipts) != 1:
        return False
    tool = receipts[0]
    attached = ((observed[0].extra or {}).get("abb") or {}).get("tool_execution") or {}
    if (not tool.get("id") or tool["id"] != attached.get("id") or ACP not in (tool.get("sources") or [])
            or tool.get("acp_tool_call_id") or tool.get("execution_status") != "succeeded"
            or not compatible(source, tool) or not compatible(receiver, tool)):
        return False
    groups = [rows for (session, call_id), rows in acp_tool_reports(bundle.native_events).items() if call_id == cid]
    if len(groups) != 1:
        return False
    rows = groups[0]
    updates = [row["data"]["update"] for row in rows]
    if (updates[0]["sessionUpdate"] != "tool_call"
            or any(u["sessionUpdate"] != "tool_call_update" for u in updates[1:])
            or any(u.get("name") not in (None, emitted["name"]) for u in updates)
            or [u["status"] for u in updates if u.get("status") in ("completed", "failed")] != ["completed"]):
        return False
    for row in rows:
        data = row["data"]
        scope = {**data, "native_session_id": data.get("session_id")}
        if not all(compatible(record, scope) for record in (source, receiver, tool)):
            return False
    raw = [u["rawInput"] for u in updates if u.get("rawInput") is not None]
    expected = json.dumps(emitted["arguments"], sort_keys=True)
    return bool(raw) and all(json.dumps(args, sort_keys=True) == expected for args in raw)


def project_inputs(steps, *, agent_id=None, bundle=None):
    """Keep the text on the receiving model step. Link a unique earlier call
    only within this trajectory. A history message alone is not an observation.
    """
    counts = Counter(c.tool_call_id for s in steps for c in s.tool_calls or [])
    aliases = {}
    if agent_id == "openclaw":
        from .adapters.openclaw import _plain
        spellings = Counter(_plain(cid) for cid in counts)
        aliases = {_plain(cid): cid for cid in counts if spellings[_plain(cid)] == 1 and _plain(cid)}
    seen, emitters = set(), {}
    for step in steps:
        if step.source in ("system", "user"):
            seen.add((step.source, None, step.message))
            if step.source == "system":
                seen.add(("developer", None, step.message))
            continue
        abb = (step.extra or {}).get("abb", {})
        model = abb.get("model_record")
        if not model:
            continue
        known = abb.get("owner") != "unknown" and not model.get("identity_conflicts")
        delivery = model.get("delivery")
        request = model.get("delivery_input") or model["input"]
        if delivery is not None:
            additions = delivery.get("model_input_delta", [])
        else:
            additions = list(delta(request, seen if known else set()))
            if additions:
                abb["model_input_delta"] = additions
        if not known:
            continue
        for entry in additions:
            cid = entry.get("tool_call_id")
            key = aliases.get(cid, cid)
            if key not in emitters:
                continue
            origin, source, call = emitters[key]
            emitted = {"id": cid, "name": call.function_name, "arguments": call.arguments}
            if not compatible(source, model, scope_keys=("run_id", "case_id", "attempt_id", "native_session_id")):
                continue
            if not _matches_request(request, entry, emitted):
                if bundle is None or bundle.builder_version < 32 or key != cid:
                    continue
                added = _added_keys(request, entry, emitted)
                if not added or not _direct_receipt(bundle, origin, source, model, emitted):
                    continue
                # This links the input only. The added arguments are not
                # attributed to either the original call or its execution.
                entry["history_added_argument_keys"] = added
            entry["source_step_id"] = origin.step_id
            if key != cid:
                entry["source_call_id"] = key
            if call.extra is None:
                call.extra = {"abb": {}}
            call.extra["abb"].setdefault("model_result_refs", []).append(
                {"step_id": step.step_id, "message_index": entry["message_index"]})
            # When the actual output is already there, cite it rather than copying it.
            if delivery is not None:
                # A capture keeps the actual input even when the observed
                # tool result becomes available in a later batch.
                continue
            results = origin.observation.results if origin.observation else []
            for index, result in enumerate(results):
                if result.source_call_id == cid and result.content == entry["content"]:
                    del entry["content"]
                    entry["observation_index"] = index
                    break
        for call in step.tool_calls or []:
            if counts[call.tool_call_id] == 1:
                emitters[call.tool_call_id] = (step, model, call)
