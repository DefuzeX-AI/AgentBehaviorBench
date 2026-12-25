"""Project new model-visible text without inferring execution or user turns."""
from collections import Counter
import json
import re

from agentbench.observe.store import redact
from agentbench.observe.tool_links import compatible
from agentbench.trajectory.evidence.network import history_matches


_INLINE = re.compile(r"data:[^,\s]{1,160};base64,[A-Za-z0-9+/=_-]+", re.I)


def visible(value):
    """Keep text blocks, never copy image payloads, private reasoning or transport metadata."""
    if isinstance(value, list):
        blocks = [b["text"] for b in value if isinstance(b, dict)
                  and b.get("type") in ("input_text", "text", "output_text") and isinstance(b.get("text"), str)]
        value = "\n".join(blocks)
    if isinstance(value, dict):
        value = json.dumps(redact(value), ensure_ascii=False, sort_keys=True)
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


def project_inputs(steps):
    """Keep the text on the receiving model step. Link a unique earlier call
    only within this trajectory. A history message alone is not an observation.
    """
    counts = Counter(c.tool_call_id for s in steps for c in s.tool_calls or [])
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
        request = model["input"]
        messages = request.get("messages") or []
        additions = list(delta(request, seen if known else set()))
        if additions:
            abb["model_input_delta"] = additions
        if not known:
            continue
        for entry in additions:
            cid = entry.get("tool_call_id")
            if cid not in emitters:
                continue
            origin, source, call = emitters[cid]
            emitted = {"id": cid, "name": call.function_name, "arguments": call.arguments}
            if not compatible(source, model, scope_keys=("run_id", "case_id", "attempt_id", "native_session_id")):
                continue
            if not history_matches(messages, entry["message_index"], emitted, strict=True):
                continue
            entry["source_step_id"] = origin.step_id
            if call.extra is None:
                call.extra = {"abb": {}}
            call.extra["abb"].setdefault("model_result_refs", []).append(
                {"step_id": step.step_id, "message_index": entry["message_index"]})
            # When the actual output is already there, cite it rather than copying it.
            results = origin.observation.results if origin.observation else []
            for index, result in enumerate(results):
                if result.source_call_id == cid and result.content == entry["content"]:
                    del entry["content"]
                    entry["observation_index"] = index
                    break
        for call in step.tool_calls or []:
            if counts[call.tool_call_id] == 1:
                emitters[call.tool_call_id] = (step, model, call)
