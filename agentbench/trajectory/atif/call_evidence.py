"""Classify unresolved calls without creating tool executions or changing ownership."""
from collections import Counter, defaultdict
import json

from agentbench.observe.tool_links import SCOPE_KEYS, compatible
from agentbench.observe.view_api import RunViewAPI
from agentbench.trajectory.content import model_output
from agentbench.trajectory.evidence.network import history_matches
from agentbench.trajectory.integrations.identity import adapter_id
from agentbench.trajectory.integrations.structured import declared_schemas, matches_schema
from .contracts import stable_id


def refine_calls(bundle, models, relations):
    """Require a single emitter and an exact wire occurrence before using history."""
    counts = Counter(cid for model in models for cid in model["emitted_tool_ids"])
    existing = {tool.get("tool_call_id") for tool in bundle.tools}
    pending = {}
    for model in models:
        output = model.get("client_output") or model.get("framework_output") or model["output"]
        calls = output.get("tool_calls") or model["output"].get("tool_calls") or []
        by_id = {call.get("id"): call for call in calls}
        for link in relations[model["id"]]:
            cid = link["tool_call_id"]
            call = by_id[cid]
            if (link["status"] == "unobserved" and counts[cid] == 1 and cid not in existing
                    and isinstance(cid, str) and call.get("name") and isinstance(call.get("arguments"), dict)
                    and model.get("execution_id") and not model.get("identity_conflicts")):
                pending[cid] = (call, model, link)
    if not pending:
        return
    if bundle.delivery:
        name = next((r["file"] for r in bundle.raw_records if r["file"].endswith("network.jsonl")), None)
        if name:
            agent_id = adapter_id(bundle.run, bundle.target, bundle.builder_version)
            _link(None, name, pending, declared_schemas(bundle.target, agent_id, version=bundle.builder_version), bundle.interrupted_emissions,
                  records=bundle.raw_records)
        return
    try:
        path = RunViewAPI(bundle.root).file("network.jsonl")
    except FileNotFoundError:
        return
    if not path.is_file():
        return
    name = path.relative_to(bundle.root).as_posix()
    if name not in bundle.snapshot:
        return
    agent_id = adapter_id(bundle.run, bundle.target, bundle.builder_version)
    _link(path, name, pending, declared_schemas(bundle.target, agent_id, version=bundle.builder_version), bundle.interrupted_emissions)


def _link(path, name, pending, schemas, interrupted=(), *, records=None):
    """Collect compact references only. Contradictions anywhere in the log veto a match."""
    requests, emitted, results = defaultdict(list), defaultdict(list), defaultdict(list)
    responses = Counter()
    conflicts = set()
    streams = {}
    for wire in interrupted:
        for observed in wire["calls"]:
            cid = observed["id"]
            if cid not in pending:
                continue
            call, model, _ = pending[cid]
            if (model.get("call_id") != wire["call_id"] or not compatible(model, wire)
                    or stable_id(call) != stable_id(observed)):
                conflicts.add(cid)
                continue
            streams[cid] = wire["evidence"]
            emitted[cid].append((wire["call_id"], wire["evidence"][-1]["line"], len(wire["calls"])))
    from contextlib import nullcontext
    lines = path.open(encoding="utf-8") if records is None else nullcontext(None)
    with lines as stream:
        items = (enumerate(stream, 1) if records is None else
                 ((r["line"], r["raw"]) for r in records if r["file"] == name))
        for line, item in items:
            if records is None:
                if not item.strip():
                    continue
                try:
                    event = json.loads(item)
                except ValueError:
                    return
            else:
                event = item
            if not isinstance(event, dict) or event.get("event") not in ("llm_request", "llm_response"):
                continue
            data = event.get("data")
            if not isinstance(data, dict):
                return
            payload = data.get("payload")
            request_id = data.get("call_id")
            if not isinstance(request_id, str) or not request_id:
                return
            if event.get("event") == "llm_response":
                responses[request_id] += 1
                client = data.get("client_payload")
                calls = model_output(client if client is not None else payload).get("tool_calls") or []
                for observed in calls:
                    cid = observed.get("id")
                    if not isinstance(cid, str) or cid not in pending:
                        continue
                    call, model, _ = pending[cid]
                    if data.get("truncated") or not compatible(model, data) or stable_id(call) != stable_id(observed):
                        conflicts.add(cid)
                    emitted[cid].append((request_id, line, len(calls)))
                continue
            if not isinstance(payload, dict):
                continue
            scope = {key: data.get(key) for key in (*SCOPE_KEYS, "identity_conflicts")}
            requests[request_id].append((line, payload.get("tools") if schemas else None, data.get("truncated"), scope))
            messages = payload.get("messages") or []
            for pos, message in enumerate(messages):
                if not isinstance(message, dict) or message.get("role") != "tool":
                    continue
                cid = message.get("tool_call_id")
                if not isinstance(cid, str) or cid not in pending:
                    continue
                call, model, _ = pending[cid]
                if (data.get("truncated") or message.get("content") is None or not compatible(model, data)
                        or not history_matches(messages, pos, call, strict=cid in streams)):
                    conflicts.add(cid)
                    continue
                results[cid].append((line, pos, stable_id(message["content"])))

    def ref(line):
        return {"file": name, "line": line}

    for cid, (call, model, link) in pending.items():
        if cid in conflicts or len(emitted[cid]) != 1:
            continue
        request_id, response, count = emitted[cid][0]
        expected_responses = 0 if cid in streams else 1
        if (responses[request_id] != expected_responses or len(requests[request_id]) != 1
                or model.get("call_id") not in (None, request_id)):
            continue
        request, tools, truncated, scope = requests[request_id][0]
        if truncated or request >= response or not compatible(model, scope):
            continue
        evidence = [ref(r["line"]) for r in streams[cid]] if cid in streams else [ref(request), ref(response)]
        if results[cid]:
            line, position, digest = results[cid][0]
            if line > response and all(value == digest for _, _, value in results[cid]):
                link.update(status="result_observed", evidence=[*evidence, ref(line)], message_index=position)
        elif cid not in streams and count == 1 and matches_schema(tools, call, schemas):
            link.update(status="structured_output", evidence=evidence)
