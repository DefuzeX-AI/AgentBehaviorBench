"""Verify MedRAX's args-only LangGraph tool dispatch from recorded callbacks."""
import ast
from collections import defaultdict
import json

from agentbench.observe.tool_links import compatible
from agentbench.trajectory.atif.contracts import stable_id


def _matches_output(outputs, content):
    """MedRAX returns str(result). ABB records tuples as lists and NumPy scalars as tags."""
    if not isinstance(content, str) or not content or outputs is None:
        return False
    if isinstance(outputs, str):
        return outputs == content
    if len(content) > 65536:
        return False

    def unpack(value):
        if isinstance(value, dict):
            if set(value) == {"type", "value"} and value["type"] in ("float32", "float64"):
                return float(value["value"])
            return {k: unpack(v) for k, v in value.items()}
        if isinstance(value, list):
            return [unpack(v) for v in value]
        return value

    try:
        # Compare the entire literal, including metadata. Never execute tool text.
        decoded = ast.literal_eval(content)
        return json.dumps(decoded, sort_keys=True, allow_nan=False) == json.dumps(
            unpack(outputs), sort_keys=True, allow_nan=False)
    except (ValueError, SyntaxError, TypeError, RecursionError, OverflowError):
        return False


def _messages(value):
    rows = value.get("messages") if isinstance(value, dict) else None
    return rows if isinstance(rows, list) and all(isinstance(m, dict) for m in rows) else []


def _same_scope(left, right):
    return compatible(left, right) and all(left.get(k) and left[k] == right.get(k)
                                           for k in ("input_id", "invocation_id"))


def _verified_calls(model, calls, children, parent, replies, end):
    """Leave duplicate IDs, identical dispatch arguments and conflicting receipts unresolved."""
    expected = stable_id([dict(id=c.get("id"), name=c.get("name"), arguments=c.get("args")) for c in calls])
    for output in (model["output"], model.get("client_output"), model.get("framework_output")):
        if output is not None and stable_id(output.get("tool_calls")) != expected:
            return
    for call in calls:
        cid, name, args = call.get("id"), call.get("name"), call.get("args")
        if not (isinstance(cid, str) and cid and isinstance(name, str) and name and isinstance(args, dict)):
            continue
        signature = stable_id(name, args)
        if sum(c.get("id") == cid or stable_id(c.get("name"), c.get("args")) == signature for c in calls) != 1:
            continue
        matches = [(t, s) for t, s in children if stable_id(t["tool_name"], t["input_arguments"]) == signature]
        results = [r for r in replies if r.get("tool_call_id") == cid]
        if len(matches) != 1 or len(results) != 1:
            continue
        (tool, child), receipt = matches[0], results[0]
        if (tool.get("tool_call_id") is not None or tool["execution_status"] != "succeeded"
                or not _same_scope(tool, parent) or not compatible(model, tool)
                or end(child) != tool["outputs"] or receipt.get("type") != "tool"
                or receipt.get("status") != "success" or receipt.get("name") != name
                or stable_id(receipt.get("args")) != stable_id(args)
                or not _matches_output(tool["outputs"], receipt.get("content"))):
            continue
        yield cid, tool


def bind_tool_ids(bundle):
    """Require a unique model -> execute -> child -> ToolMessage round trip."""
    records = {(r["file"], r["line"]): r["raw"] for r in bundle.raw_records}

    def end(span):
        if span.get("identity_conflicts") or span.get("status") != "complete" or len(span["evidence"]) != 2:
            return None
        start, stop = [records.get((ref["file"], ref["line"]), {}) for ref in span["evidence"]]
        if start.get("event") != "span_start" or stop.get("event") != "span_end":
            return None
        return stop["data"].get("output")

    emitters = defaultdict(list)
    for model in bundle.models:
        span = bundle.spans.get(model.get("span"))
        if not span or model["status"] != "complete":
            continue
        output = end(span)
        generations = output.get("generations") if isinstance(output, dict) else None
        match generations:
            case [[{"message": {"id": str(mid), "type": "ai"} as message}]] if mid:
                emitters[mid].append((model, span, message))

    groups = defaultdict(list)
    for tool in bundle.tools:
        child = bundle.spans.get(tool.get("span"))
        if child and child["kind"] == "tool":
            groups[child["parent"]].append((tool, child))

    proposals = defaultdict(list)
    for key, children in groups.items():
        parent = bundle.spans.get(key)
        if not parent or parent["kind"] != "chain" or parent["name"] != "execute":
            continue
        inputs, replies = _messages(parent["input"]), _messages(end(parent))
        if not inputs or not replies:
            continue
        ai = inputs[-1]
        mid = ai.get("id")
        if ai.get("type") != "ai" or not isinstance(mid, str) or len(emitters[mid]) != 1:
            continue
        model, span, emitted = emitters[mid][0]
        process = bundle.spans.get(span["parent"])
        if (emitted != ai or not _same_scope(model, parent) or not _same_scope(span, parent)
                or not process or process["kind"] != "chain"
                or process["name"] != "process" or not parent["parent"]
                or process["parent"] != parent["parent"] or not _same_scope(process, parent)):
            continue
        calls = ai.get("tool_calls")
        if not isinstance(calls, list) or not all(isinstance(c, dict) for c in calls):
            continue
        for cid, tool in _verified_calls(model, calls, children, parent, replies, end):
            proposals[model["id"], cid].append((tool, parent))

    for (_, cid), candidates in proposals.items():
        if len(candidates) != 1:
            continue
        tool, parent = candidates[0]
        if any(t.get("tool_call_id") == cid and compatible(t, tool) for t in bundle.tools):
            continue
        tool.update(tool_call_id=cid, tool_id_protocol="medrax_execute")
        tool["evidence"].extend(parent["evidence"])
