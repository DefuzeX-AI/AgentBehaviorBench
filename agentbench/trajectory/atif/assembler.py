"""Assemble official Harbor models from resolved ABB evidence."""
from dataclasses import asdict
import json

from harbor.models.trajectories import (Agent, Step, Trajectory, ToolCall,
    Observation, ObservationResult, SubagentTrajectoryRef, Metrics, FinalMetrics)
from agentbench.trajectory.evidence.clock import clock
from . import SCHEMA_VERSION
from .contracts import EvidenceIssue
from .otel_times import SpanTimes
from .tool_sets import ToolSets


def text(value):
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)


def _metrics(output):
    usage = output.get("usage")
    if not isinstance(usage, dict):
        return None
    values = {}
    for target, sources in {"prompt_tokens": ("prompt_tokens", "input_tokens"),
                            "completion_tokens": ("completion_tokens", "output_tokens")}.items():
        for source in sources:
            if type(usage.get(source)) is int and usage[source] >= 0:
                values[target] = usage[source]
                break
    details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    if type(cached) is int and cached >= 0:
        values["cached_tokens"] = cached
    cost = usage.get("cost")
    if type(cost) in (int, float) and cost >= 0:
        values["cost_usd"] = cost
    return Metrics(**values, extra={"abb": {"recorded_usage": usage}}) if values else None


def assemble_atif(bundle, graph, provenance):
    pending = {nid: [] for nid in graph.nodes}
    tools = {t["id"]: t for t in bundle.tools}
    attached, issues = set(), graph.issues
    clocks = SpanTimes(bundle, issues)
    delivery = bundle.delivery
    # Client request slots carry their own deduplicated inventories, including
    # those belonging to requests which have not returned yet.
    tool_sets = ToolSets() if bundle.builder_version >= 29 and not delivery else None

    def operation_time(record):
        native = [r for r in record.get("agent_otel", []) if r.get("start_time") and r.get("unix_nano")]
        if len(native) == 1:
            return {**native[0], "unix_nano": int(native[0]["unix_nano"])}
        span = bundle.spans.get(record.get("span")) or {}
        native = span.get("native_id")
        # The wire lead is an association estimate, never a captured timestamp.
        # Present an unpaired model request at its recorded time in every branch.
        if (bundle.builder_version >= 28 and not native and record.get("source") == "wire"
                and record.get("kind") == "model"):
            return clock(record.get("timestamp"))
        # A record merged in from the wire or ACP carries its own clock.
        return clocks.start(record, native) if native else record.get("clock")

    def unassigned(record):
        timing = operation_time(record)
        entry = {**record, "timestamp": timing["start_time"] if timing else None, "ended_at": None}
        if tool_sets is not None and record["kind"] == "model":
            tool_sets.attach_model(entry, record)
        return entry

    def order(record, timing):
        # Without a clock the original source line still preserves local order.
        first = min(((ref["file"], ref["line"] or 0) for ref in record["evidence"]), default=("", 0))
        return (0, timing["unix_nano"], first) if timing else (1, 0, first)

    revision = provenance.get("agent_revision") or "unknown"
    if revision == "unknown" and not bundle.streaming:
        issues.append(EvidenceIssue("missing_agent_revision", "No frozen revision in historical evidence"))
    delegation_by_tool = {}
    for link in graph.delegations:
        delegation_by_tool.setdefault(link.tool_id, []).append(link)

    frozen = (bundle.target.get("runtime") or {}).get("atif") or {}
    show_unassigned = bool(delivery) or bundle.exported_steps or (
        bundle.source == "langfuse" and provenance.get("builder_version", 0) >= 13
        and frozen.get("unassigned_steps") is True)

    def placed(record):
        """Where a record's step goes, and what the step says about it.

        A visible orphan stands in the root without acquiring root ownership."""
        owner = graph.owners[record["id"]]
        noted = {"sources": list(record["sources"])} if record.get("sources") else {}
        if owner is None and show_unassigned and (not delivery or record["kind"] == "model"):
            return graph.root_id, {**noted, "owner": "unknown"}
        return owner, noted

    def observed(tool, call_id=None):
        return ObservationResult(source_call_id=call_id, content=text(tool.get("outputs")),
            extra={"abb": {"record_ids": [tool["id"]], "tool_execution": tool}},
            subagent_trajectory_ref=[SubagentTrajectoryRef(trajectory_id=link.child_id)
                for link in delegation_by_tool.get(tool["id"], [])] or None)

    for model in bundle.models:
        owner, noted = placed(model)
        if owner is None:
            continue
        output = model.get("client_output") or model["output"]
        call_output = model.get("client_output") or model.get("framework_output") or output
        calls, observations, malformed = [], [], []
        if model.get("terminal_failure"):
            noted["terminal_failure"] = model["terminal_failure"]
        for call in call_output.get("tool_calls") or output.get("tool_calls") or []:
            if not call.get("id") or not call.get("name") or not isinstance(call.get("arguments"), dict):
                issues.append(EvidenceIssue("incomplete_tool_call", "Tool call cannot be represented as complete ATIF arguments", [model["id"]]))
                malformed.append(call)
                continue
            executed, annotation = [], {}
            for relation in graph.tool_relations[model["id"]]:
                if relation["tool_call_id"] == call["id"] and relation["status"] in ("structured_output", "result_observed"):
                    annotation = {"kind": relation["status"], "evidence": relation["evidence"]}
                    if "message_index" in relation:
                        annotation["message_index"] = relation["message_index"]
                if relation["tool_call_id"] == call["id"] and relation["status"] == "exact":
                    for tid in relation["interaction_ids"]:
                        if graph.owners[tid] == graph.owners[model["id"]] and tid not in attached:
                            observations.append(observed(tools[tid], call["id"]))
                            attached.add(tid)
                            executed.extend(tools[tid].get("sources") or [])
            # The records that saw this call executed.
            if executed:
                annotation["sources"] = list(dict.fromkeys(executed))
            calls.append(ToolCall(tool_call_id=call["id"], function_name=call["name"], arguments=call["arguments"],
                                  extra={"abb": annotation} if annotation else None))
        reasoning = output.get("reasoning")
        timing = operation_time(model)
        if (bundle.builder_version >= 28 and model.get("source") == "wire" and timing
                and timing != model.get("clock") and not model.get("agent_otel") and not model.get("span")):
            noted["timing"] = {"basis": "network_request", "network_request": model["timestamp"]}
        if malformed and bundle.builder_version >= 34:
            # ATIF arguments must be an object. Keep the recorded call beside the step.
            noted["malformed_tool_calls"] = malformed
        step = Step(step_id=1, source="agent", timestamp=timing["start_time"] if timing else None,
            message=text(output.get("text")), reasoning_content=reasoning if isinstance(reasoning, str) else None,
            model_name=model["output"].get("model") or model["input"].get("model"),
            tool_calls=calls or None, observation=Observation(results=observations) if observations else None,
            metrics=_metrics(model["output"]), llm_call_count=1,
            extra={"abb": {"record_ids": [model["id"]], "model_record": model, **noted}})
        pending[owner].append((order(model, timing), model["id"], step))
    for tool in bundle.tools:
        owner, noted = placed(tool)
        if owner is None or tool["id"] in attached or delivery:
            continue
        timing = operation_time(tool)
        pending[owner].append((order(tool, timing), tool["id"],
            Step(step_id=1, source="agent", timestamp=timing["start_time"] if timing else None, message="",
                 observation=Observation(results=[observed(tool)]),
                 extra={"abb": {"kind": "independent_tool",
                                "association": "nested" if tool.get("parent_tool_call_id") else "unlinked", **noted}})))

    from .replies import root_steps
    from .timeline import timeline_steps
    # Merged records share one timeline; without every prompt's start the
    # identifier-based turn placement stands.
    if delivery:
        # Request arrival fixes the slot for both saved and open captures.
        by_id = {rid: (nid, step) for nid, items in pending.items() for _, rid, step in items}
        callers = {m["call_id"]: by_id[m["id"]][0] for m in bundle.models if m["id"] in by_id}
        for items in pending.values():
            items.clear()
        for index, item in enumerate(delivery.timeline):
            if isinstance(item, dict):
                cid = item["extra"]["abb"].get("call_id")
                nid, step = callers.get(cid, graph.root_id), Step(step_id=1, **item)
            elif item in by_id:
                nid, step = by_id[item]
            else:
                continue
            pending[nid].append(((0, index, ()), "", step))
        root_rows = [step for _, _, step in pending[graph.root_id]]
    else:
        root_rows = timeline_steps(bundle, pending[graph.root_id], issues) if bundle.exported_steps else None
    if root_rows is None:
        root_rows = root_steps(bundle, pending[graph.root_id], issues, clocks)
    pending[graph.root_id] = [((0, i, ()), "", step) for i, step in enumerate(root_rows)]
    for nid, node in graph.nodes.items():
        if nid != graph.root_id and node.input is not None:
            # A merged record of the delegating call dates the task it handed over.
            spawn = next((tools[link.tool_id] for link in graph.delegations
                          if link.child_id == nid and tools.get(link.tool_id, {}).get("sources")), None)
            timing = operation_time(spawn) if spawn else None
            pending[nid].append(((-1,), "!input", Step(step_id=1, source="user", message=text(node.input),
                timestamp=timing["start_time"] if timing else None,
                extra={"abb": {"kind": "child_input", "evidence": node.evidence,
                               **({"sources": list(spawn["sources"])} if spawn else {})}})))
        owned_models = sorted((m for m in bundle.models if graph.owners[m["id"]] == nid),
                              key=lambda m: order(m, operation_time(m)))
        if owned_models and not delivery:
            first = owned_models[0]["input"]
            systems = [m.get("content") for m in first.get("messages") or []
                       if isinstance(m, dict) and m.get("role") in ("system", "developer")]
            if first.get("system") is not None:
                systems.insert(0, first["system"])
            if first.get("instructions") is not None:
                systems.insert(0, first["instructions"])
            for i, message in enumerate(systems):
                pending[nid].append(((-2,), str(i), Step(step_id=1, source="system", message=text(message))))

    # Children without any real step remain a gap, never a dangling reference.
    valid_nodes = {nid for nid, steps in pending.items() if steps}
    for nid in graph.nodes:
        if nid not in valid_nodes:
            issues.append(EvidenceIssue("empty_execution", "Execution has no representable recorded steps", [nid]))
    for rows in pending.values():
        for _, _, step in rows:
            if step.observation:
                for result in step.observation.results:
                    result.subagent_trajectory_ref = [r for r in result.subagent_trajectory_ref or []
                                                      if r.trajectory_id in valid_nodes] or None
    if graph.root_id not in valid_nodes:
        raise ValueError("No observed steps for a valid root ATIF trajectory")

    def build(nid, ancestors):
        if nid in ancestors:
            raise ValueError("Cyclic execution graph")
        node = graph.nodes[nid]
        steps = [s for _, _, s in sorted(pending[nid], key=lambda x: (x[0], x[1]))]
        for i, step in enumerate(steps, 1):
            step.step_id = i
            if tool_sets is not None:
                abb = (step.extra or {}).get("abb", {})
                if "model_record" in abb:
                    tool_sets.attach_model(abb, abb["model_record"])
        if bundle.builder_version >= 28:
            from .model_context import project_inputs
            project_inputs(steps, agent_id=bundle.run.get("agent_id") if delivery else None, bundle=bundle)
        children = [build(cid, {*ancestors, nid}) for cid, child in sorted(graph.nodes.items())
                    if child.parent_id == nid and cid in valid_nodes]
        extra = {"execution": asdict(node)}
        if nid != graph.root_id:
            extra["version_missing_reason"] = "No independent child Agent revision was recorded"
        if nid == graph.root_id:
            extra.update(source=bundle.source, provenance=provenance, invocations=bundle.inputs,
                unassigned_records=[unassigned(r) for r in bundle.models + bundle.tools if placed(r)[0] is None],
                native_events=bundle.native_events, issues=[asdict(i) for i in issues])
            if delivery:
                extra["delivery"] = delivery.metadata
                # The graph stays in the bundle. Keep compact native ancestry
                # beside the steps so a consumer can follow delegation evidence.
                if bundle.spans:
                    extra["span_links"] = [
                        {k: span[k] for k in ("id", "parent", "kind", "name", "native_id", "tool_call_id")
                         if span.get(k) is not None} for span in bundle.spans.values()]
            if bundle.unassigned_agent_spans:
                extra["unassigned_agent_spans"] = bundle.unassigned_agent_spans
            extra["raw_records"] = [] if bundle.streaming else bundle.raw_records
            extra["auxiliary_artifacts"] = bundle.auxiliary_artifacts
            extra["delegation_facts"] = graph.delegation_facts
            if bundle.builder_version >= 28 and not delivery:
                from .wire_supplement import wire_supplement
                failed = []
                unmatched = wire_supplement(bundle, tool_sets, failed)
                if failed:
                    extra["failed_tool_requests"] = failed
                if unmatched:
                    extra["unassigned_model_calls"] = unmatched
            if tool_sets is not None and tool_sets.values:
                extra["tool_sets"] = tool_sets.values
            if bundle.coverage:
                extra["coverage"] = bundle.coverage
        doc = Trajectory(schema_version=SCHEMA_VERSION, trajectory_id=nid, session_id=bundle.run["run_id"],
            agent=Agent(name=node.name, version=revision if nid == graph.root_id else "unknown"),
            steps=steps, subagent_trajectories=children or None, extra={"abb": extra})
        metrics = [step.metrics for step in steps if step.llm_call_count == 1]
        values = {}
        # Partial known sums are not mislabelled as complete totals.
        for field, total in (("prompt_tokens", "total_prompt_tokens"), ("completion_tokens", "total_completion_tokens"),
                             ("cached_tokens", "total_cached_tokens"), ("cost_usd", "total_cost_usd")):
            local = [getattr(m, field) if m else None for m in metrics]
            descendants = [getattr(c.final_metrics, total) if c.final_metrics else None for c in children]
            if local + descendants and all(v is not None for v in local + descendants) and not (
                nid == graph.root_id and any(graph.owners[m["id"]] is None for m in bundle.models)):
                values[total] = sum(local + descendants)
        doc.final_metrics = FinalMetrics(**values, total_steps=len(steps),
            extra={"abb": {"metrics_scope": "execution_and_descendants", "unknown_model_usage": sum(m is None for m in metrics)}})
        return doc

    return build(graph.root_id, set())
