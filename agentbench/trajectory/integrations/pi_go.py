"""Pi-Go v0.3.4 records ADK operations and restarts ACP call IDs per prompt."""
from collections import Counter, defaultdict

from agentbench.observe.tool_links import compatible
from ..evidence.clock import clock
from . import decode_json
from .acp import ToolIdAdapter
from .receipts import same

_SCOPE = "gcp.vertex.agent"
_INVOCATION = "gcp.vertex.agent.invocation_id"


def _inside(parent, timestamp):
    value = clock(timestamp)
    return (value and parent.get("start_time_unix_nano") and parent.get("end_time_unix_nano")
            and int(parent["start_time_unix_nano"]) <= value["unix_nano"] <= int(parent["end_time_unix_nano"]))


def _receipt(events, executions):
    if len(events) != 2:
        return set()
    first, last = (e["data"]["update"] for e in events)
    if (first.get("sessionUpdate") != "tool_call" or first.get("status") != "in_progress"
            or last.get("sessionUpdate") != "tool_call_update" or last.get("status") != "completed"):
        return set()
    ids = set()
    for cid, (tool, parent, args, result) in executions.items():
        if (not all(e["data"].get("session_id") == parent["native_session_id"]
                    and compatible(e["data"], tool) and _inside(parent, e.get("timestamp")) for e in events)
                or not same(last.get("rawOutput"), result)):
            continue
        # The ACP UI may expose file_path again under path.
        raw = first.get("rawInput")
        if same(raw, args) or ("file_path" in args and "path" not in args
                               and same(raw, {**args, "path": args["file_path"]})):
            ids.add(cid)
    return ids


def _matches(span, wire, executions):
    a = span["attributes"]
    out = wire.get("client_output") or wire["output"]
    usage = out.get("usage") or {}
    calls = out.get("tool_calls") or []
    if not (a.get("gen_ai.request.model") and a["gen_ai.request.model"] == wire["input"].get("model")
            and out.get("finish_reason") == ("tool_calls" if calls else "stop")
            and a.get("gen_ai.response.finish_reasons") == (["tool_call"] if calls else ["stop"])):
        return False
    for key, count in (("input_tokens", usage.get("prompt_tokens")),
                       ("output_tokens", usage.get("completion_tokens")),
                       ("cache_read.input_tokens", (usage.get("prompt_tokens_details") or {}).get("cached_tokens"))):
        if type(count) is not int or str(a.get("gen_ai.usage." + key)) != str(count):
            return False
    for call in calls:
        if call.get("id") not in executions:
            return False
        _, parent, _, _ = executions[call["id"]]
        if parent["trace_id"] != span["trace_id"] or parent["span_id"] != span["parent_span_id"]:
            return False
    return True


def prepare(source, items):
    from .native_acp import bind, model_pairs

    native = [s for s in items if s["origin"] == "agent_native" and s["scope"].get("name") == _SCOPE]
    parents = {(s["trace_id"], s["span_id"]): s for s in native
               if s["attributes"].get("gen_ai.operation.name") == "invoke_agent"
               and s["native_session_id"] and s["attributes"].get(_INVOCATION)}
    counts = Counter(s["tool_call_id"] for s in items if s["kind"] == "tool")
    emitted = defaultdict(list)
    for wire in source.network:
        for call in (wire.get("client_output") or wire["output"]).get("tool_calls") or []:
            if isinstance(call.get("id"), str):
                emitted[call["id"]].append(call)
    executions, models = {}, []
    for s in native:
        parent = parents.get((s["trace_id"], s["parent_span_id"]))
        if not parent or not compatible(parent, s) or s["status"].get("code") == 2:
            continue
        attrs = s["attributes"]
        if (s["kind"] == "model" and attrs.get("gen_ai.operation.name") == "generate_content"
                and attrs.get(_INVOCATION) == parent["attributes"][_INVOCATION]
                and attrs.get("gcp.vertex.agent.event_id") and "gen_ai.output.messages" not in attrs):
            models.append(s)
        if s["kind"] != "tool" or not s.get("end_time"):
            continue
        args = decode_json(attrs.get("gcp.vertex.agent.tool_call_args"))
        result = decode_json(attrs.get("gcp.vertex.agent.tool_response"))
        if not isinstance(args, dict) or not isinstance(result, dict):
            continue
        attrs = dict(attrs)
        attrs.setdefault("gen_ai.tool.call.arguments", args)
        attrs.setdefault("gen_ai.tool.call.result", result)
        s["attributes"] = attrs
        cid = s["tool_call_id"]
        if not cid or counts[cid] != 1 or len(emitted[cid]) != 1:
            continue
        call = emitted[cid][0]
        if (call.get("name") != attrs.get("gen_ai.tool.name") or not same(call.get("arguments"), args)
                or not same(args, decode_json(attrs["gen_ai.tool.call.arguments"]))
                or not same(result, decode_json(attrs["gen_ai.tool.call.result"]))):
            s["identity_conflicts"] = ["pi_go_tool_payload"]
            continue
        executions[cid] = (s, parent, args, result)
    if source.tool_ids == ToolIdAdapter():
        source.tool_ids = ToolIdAdapter(protocol="pi_go", split_invocations=True,
                                        receipts=lambda events: _receipt(events, executions))
    # These spans have usage and ancestry, but no assistant message.
    for span, wire in model_pairs(models, source.network, lambda s, w: _matches(s, w, executions)):
        bind(span, wire, "usage_only")
