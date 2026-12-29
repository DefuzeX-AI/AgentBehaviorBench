"""Read existing ABB evidence, retaining chain nodes and original payloads.

Which records become model and tool steps is the step source's decision
(``sources/``); this module reads what every source shares.
"""
from collections import Counter
from copy import deepcopy
from pathlib import Path
import json

from agentbench.observe.artifact_paths import SESSION_OUTPUT, canonical_relative
from agentbench.observe.interactions import InteractionIndex, _files
from agentbench.observe.input_artifacts import read_input_artifacts
from agentbench.observe.view_api import RunViewAPI
from agentbench.trajectory.association import bind_sessions, correlate
from agentbench.trajectory.evidence import BufferedRecord, references
from agentbench.trajectory.evidence.clock import clock
from agentbench.trajectory.evidence.network import LiveWire, interrupted_emissions, network_models
from agentbench.trajectory.evidence.otel import content, operations
from agentbench.trajectory.integrations.acp import create_tool_id_adapter
from agentbench.trajectory.integrations.identity import adapter_id
from agentbench.trajectory.integrations.native_acp import prepare_native
from agentbench.trajectory.integrations.reply_evidence import annotate_replies
from . import BUILDER_VERSION
from .contracts import EvidenceBundle, EvidenceIssue, stable_id
from .provenance import snapshot, ensure_unchanged
from .sources import AcpWireSource, LangfuseSource, declared, select
from .sources.base import _scope


_LLM = {"llm_request", "llm_response", "llm_error", "observation_error", "client_response"}
_ACP = {"session", "session_update", "prompt_started", "prompt_completed", "permission", "failure"}


class TraceBuffer:
    """Single-writer, append-only input. No model or tool projection lives here."""

    def __init__(self, run_id, agent_id, *, target=None, profile=None, run=None, require_client=False):
        self.run_id, self.agent_id = run_id, agent_id
        self.target, self.profile = target or {}, profile
        self.run = run or {}
        self.require_client = require_client
        self.artifacts, self.rows, self.turns = {}, [], []
        # Positions refer to this buffer's owned, append-only events, never to
        # the provider's (potentially reused) call IDs or to ATIF step numbers.
        self._wire = LiveWire()
        self._framework = []
        self._delivery = []
        self._decoded = {}
        self._acp = []
        self._lines = Counter()

    def turn(self, number, value):
        if not any(n == number for n, _, _ in self.turns):
            self.turns.append((number, deepcopy(value), len(self._delivery)))

    def event(self, row, *, file="logs/network.jsonl", line=None):
        event, data = row.get("event"), row.get("data")
        if file == "otel/spans.jsonl":
            context = row.get("context") or {}
            if (not isinstance(context, dict) or row.get("run_id") not in (None, self.run_id)
                    or context.get("run_id") not in (None, self.run_id)
                    or context.get("agent_id") not in (None, self.agent_id)):
                return False
        elif not isinstance(data, dict) or not isinstance(event, str):
            return False
        elif event in _LLM:
            if (row.get("run_id") not in (None, self.run_id) or data.get("run_id") not in (None, self.run_id)
                    or data.get("agent_id") not in (None, self.agent_id)):
                return False
        elif event in _ACP and file.endswith("network.jsonl"):
            file = "steps/session/acp-events.jsonl"
        elif event.startswith("span_") and file.endswith("network.jsonl"):
            file = "steps/session/framework.jsonl"
        # A complete JSON sidecar has a file reference, not a JSONL line.
        if file.endswith(".jsonl"):
            self._lines[file] = max(line or self._lines[file] + 1, self._lines[file])
            line = line or self._lines[file]
        record = BufferedRecord(file=file, line=line, raw=deepcopy(row))
        self.rows.append(record)
        if file != "otel/spans.jsonl" and event in _LLM:
            self._delivery.append(record)
        if canonical_relative(file) == "logs/network.jsonl" and event != "client_response":
            self._wire.append(record)
        elif file.endswith("framework.jsonl") and event != "client_response":
            self._framework.append(record)
        elif file.endswith("acp-events.jsonl"):
            self._acp.append(record)
        return True

    def evidence(self):
        return read_evidence(self, include_network=False)


def _capture_inputs(api, records, inputs, issues):
    """Locate turns by recorded execution starts. Never read an earlier ATIF export."""
    events, starts = [], {}
    for row in records:
        raw = row["raw"]
        if raw.get("event") == "execution_start" and row["file"].endswith("/framework.jsonl"):
            starts[row["file"].rsplit("/", 1)[0]] = (clock(raw.get("timestamp")) or {}).get("unix_nano")
        if row["file"].endswith("network.jsonl") and raw.get("event") in _LLM:
            events.append(row)
    events.sort(key=lambda r: r["line"])
    turns = []
    for i, item in enumerate(inputs, 1):
        turn = api.read(f"request/turns/{i:04d}.json") or {}
        value = turn.get("input", (item.get("record") or {}).get("payload"))
        if value is None:
            continue
        start = starts.get(item["folder"])
        if not start and len(inputs) > 1:
            issues.append(EvidenceIssue("unknown_turn_boundary", "Missing chat execution start", [item["folder"]]))
        offset = next((j for j, r in enumerate(events) if r["raw"].get("event") == "llm_request"
                       and (not start or (clock(r["raw"].get("timestamp")) or {}).get("unix_nano", 0) >= start)),
                      len(events))
        turns.append((i, value, offset))
    return events, turns


def read_evidence(directory, *, allow_incomplete=False, include_network=True, run=None, source=None,
                  builder_version=BUILDER_VERSION):
    stream = directory if isinstance(directory, TraceBuffer) else None
    if stream is not None:
        root, before = Path(), {}
        run = {**stream.run, "run_id": stream.run_id, "agent_id": stream.agent_id}
        target = deepcopy(stream.target)
        profile = stream.profile
        rows = list(stream.rows)
        values = deepcopy(stream.artifacts)
        # The mailbox and worker use the same turn number. While a request is
        # still being written, index the host turn in memory only.
        # A completed worker record always wins over this provisional input.
        if builder_version >= 32:
            for number, value, _ in stream.turns:
                ordinal = f"{number:04d}"
                name = f"steps/{ordinal}/input.json"
                if name not in values:
                    values[name] = {"input_id": ordinal, "payload": deepcopy(value)}
        read = values.get
        folders = sorted({k.rsplit("/", 1)[0] for k in values if k.endswith("/input.json")})
        capture = True
    else:
        root = Path(directory).resolve(strict=True)
        api = RunViewAPI(root)
        read = api.read
        before = snapshot(root)
        run = dict(run) if run is not None else read("run.json") or {}
        target = read("request/target.json") or {}
        profile = (read("otel/status.json") or {}).get("profile")
        folders = list(api.outputs())
        capture = builder_version >= 31 and ("client_responses" in run or any(
            name.startswith("logs/client_responses/") for name in before))
    terminal = {"succeeded", "failed", "cancelled", "interrupted", "stopped", "completed", "degraded"}
    if not stream and run.get("status") not in terminal and not allow_incomplete:
        raise ValueError("Run is not known to be finished; use --allow-incomplete")
    artifacts = [(folder, *read_input_artifacts(folder, read)) for folder in folders]
    frozen = (target.get("runtime") or {}).get("atif") or {}
    if source is None:
        source = declared(target, [{"request": request} for _, _, request in artifacts])
        if not frozen.get("source") and source == "langgraph" and profile == "langfuse-auto":
            source = "langfuse"
    source = select(source)
    source.builder_version = builder_version
    agent_id = adapter_id(run, target, builder_version)
    if isinstance(source, LangfuseSource):
        source.configure_adapters(agent_id)

    def wire(name):
        return canonical_relative(name) == canonical_relative("network.jsonl")

    # Exclude the interceptor at the input boundary, before any wire/callback
    # join. A framework span then contributes its own payload even on retries.
    # A source that merges the wire record reads it apart from that join.
    def selected(name):
        return capture or include_network or source.reads_network or not wire(name)

    def indexed(keep):
        if stream:
            # Preserve positions in the original streams. Index callbacks and
            # wire exchanges independently, just as for on-disk evidence.
            return InteractionIndex(root, [], rows=stream._framework,
                artifacts={k: {"value": v, "timestamp": None} for k, v in values.items() if keep(k)})

        found = InteractionIndex(root, [file for file in _files(root) if keep(file[0])])
        for records in found.groups.values():
            for record in records:
                record["file"] = api.file(record["file"]).relative_to(root).as_posix()
        return found

    index = indexed(lambda name: not wire(name) or include_network and not capture and not source.reads_network)
    issues = [EvidenceIssue("invalid_record", text) for text in index.warnings]
    if not stream and run.get("status") not in terminal:
        issues.append(EvidenceIssue("incomplete_run", "Snapshot of an unfinished or unknown run"))
    elif not stream and run.get("status") not in {"succeeded", "completed"}:
        issues.append(EvidenceIssue("run_not_succeeded", "Recorded run status: " + str(run.get("status"))))
    if not run.get("run_id"):
        run = {**run, "run_id": stable_id("anonymous-evidence", before)}
        issues.append(EvidenceIssue("missing_run_id", "Export identity derived from evidence digests"))
    raw_records = {}
    if not stream:
        for row in index.rows:
            for record in index.groups[row["id"]]:
                raw_records[(record["file"], record["line"])] = deepcopy(record)
    inputs = []
    for folder, record, request in artifacts:
        inputs.append({"folder": folder, "record": record, "request": request,
                       "result": read(f"{folder}/result.json"),
                       "acp_summary": read(f"{folder}/acp-summary.json"),
                       "context": {k: v for k, v in index.contexts.get(folder, {}).items()
                                   if k in _scope({})}})
    if stream and builder_version >= 32:
        _live_contexts(inputs, stream._framework, stream)
    if builder_version >= 13 and "reply_field" in frozen and source.reply_steps:
        field = frozen["reply_field"]
        if not isinstance(field, str) or not field.strip():
            raise ValueError("[atif] reply_field must name one output field")
        from .replies import reply_text
        for item in inputs:
            item["reply_field"] = field
            if (item["result"] or {}).get("status") == "succeeded" and reply_text(item) is None:
                issues.append(EvidenceIssue("missing_declared_reply", "No text in declared reply field: " + item["folder"]))
    models, tools, spans, native = source.recorded(index, include_network=include_network, issues=issues)
    if source.reads_network:
        # Unparsed lines are reported below with the other raw records.
        source.read_network(stream._wire if stream else indexed(wire))
    auxiliary = {}
    shared_summary = SESSION_OUTPUT + "/acp-summary.json"
    if stream:
        raw_records = {(r["file"], r["line"]): r for r in rows if r["file"].endswith(".jsonl")}
        if shared_summary in values:
            auxiliary[shared_summary] = values[shared_summary]
        if profile:
            auxiliary["otel/status.json"] = {"profile": profile}
    else:
        if shared_summary in before:
            auxiliary[shared_summary] = read(shared_summary)
        for name in before:
            if not selected(name):
                continue
            if (name.startswith("otel/") or name.endswith(".jsonl") or "/otel" in name
                    or name.endswith("execution-environment.json") or name.startswith("request/native-config-")
                    or name == "request/experiment.json"):
                value = api.file(name).read_text(encoding="utf-8")
                if name.endswith(".jsonl"):
                    for n, line in enumerate(value.splitlines(), 1):
                        if not line.strip():
                            continue
                        try:
                            raw = json.loads(line)
                        except ValueError:
                            raw = {"unparsed_line": line}
                            issues.append(EvidenceIssue("invalid_raw_record", f"{name}:{n}"))
                        raw_records[(name, n)] = {"file": name, "line": n, "raw": raw}
                else:
                    auxiliary[name] = json.loads(value)
    # Source order is scoped to each file. In-memory rows can share a line
    # number when a callback replaces a provisional event.
    acp = stream._acp if stream else (r for r in raw_records.values() if r["file"].endswith("acp-events.jsonl"))
    for row in acp:
        raw = row["raw"]
        if not isinstance(raw, dict) or "unparsed_line" in raw:
            issues.append(EvidenceIssue("invalid_acp_event", f"{row['file']}:{row['line']}"))
            continue
        native.append({"data": raw.get("data", {}), "event": raw.get("event"), "timestamp": raw.get("timestamp"),
                       "evidence": references([row])})
    bind_sessions(tools, native)
    if source.reads_network:
        source.tool_ids = create_tool_id_adapter(
            target, agent_id=agent_id, source=source.name, network=source.network, version=builder_version,
            native=native, tools=tools, live=bool(stream))
    agent_spans, adopted = [], []
    acp_sessions = {session for event in native
                    if isinstance(session := (event.get("data") or {}).get("session_id"), str)}
    exported = operations(raw_records.values(), acp_sessions=acp_sessions, legacy=builder_version < 12)
    if source.reads_network and builder_version >= 17:
        exported = prepare_native(agent_id, source, exported)
    if builder_version >= 26 and source.name == "acp_otel" and agent_id in ("aster", "kilo-code"):
        from agentbench.trajectory.integrations.session_reports import bind_session
        exported = list(exported)
        bind_session(agent_id, source, exported, native)
    if builder_version >= 23 and source.name == "acp_otel":
        exported = annotate_replies(agent_id, source.network, inputs, exported)
    for item, record in correlate(models + tools, exported):
        ref = references([item["ref"]])[0]
        if record is None:
            record = item.get("matched_wire")
        if record is None:
            record = source.adopt(item, issues)
            if record is None:
                agent_spans.append({**ref, "trace_id": item["trace_id"], "span_id": item["span_id"],
                    "parent_span_id": item["parent_span_id"], "origin": item["origin"], "operation": item["kind"],
                    "name": item["name"], **content(item)})
                continue
            (tools if record["kind"] == "tool" else models).append(record)
            adopted.append(record)
        record["evidence"].append(ref)
        record.setdefault("agent_otel", []).append({**ref, "trace_id": item["trace_id"],
            "span_id": item["span_id"], "parent_span_id": item["parent_span_id"], "origin": item["origin"], "start_time": item.get("start_time"),
            "unix_nano": item.get("start_time_unix_nano")})
    bind_sessions([record for record in adopted if record["kind"] == "tool"], native)
    source.complete(models, tools, native, issues, agent_spans)
    if builder_version >= 26 and source.name == "acp_wire" and agent_id == "dotcraft":
        from agentbench.trajectory.integrations.session_reports import nested_tools
        nested_tools(models, tools, native)
    bundle = EvidenceBundle(root, run, before, inputs, models, tools, spans, native, issues,
                            target, list(raw_records.values()), auxiliary)
    bundle.streaming = bool(stream)
    bundle.unassigned_agent_spans = agent_spans
    bundle.builder_version = builder_version
    if builder_version >= 24 and source.reads_network:
        bundle.interrupted_emissions = interrupted_emissions(source.network)
    bundle.source, bundle.reply_steps, bundle.exported_steps = source.name, source.reply_steps, source.exported_steps
    if isinstance(source, AcpWireSource):
        source.validate(bundle)
    if getattr(source, "non_recording_parents", None):
        bundle.coverage["non_recording_parents"] = [
            {"trace_id": trace, "span_id": child, "parent_span_id": parent}
            for (trace, child), parent in sorted(source.non_recording_parents.items())
        ]
    if builder_version >= 14:
        failures = Counter(m["terminal_failure"]["status"] for m in models if m.get("terminal_failure"))
        if failures:
            bundle.coverage["recorded_model_failures"] = dict(failures)
    if builder_version >= 27 and source.name == "langgraph" and agent_id == "medrax":
        from agentbench.trajectory.integrations.medrax import bind_tool_ids
        bind_tool_ids(bundle)
    if builder_version >= 13 and isinstance(source, LangfuseSource):
        source.bind_tool_ids(bundle)
        from .sources.response_coverage import check_responses
        if capture:
            check_responses(bundle, None, records=bundle.raw_records)
        else:
            try:
                network = api.file("network.jsonl")
            except FileNotFoundError:
                pass
            else:
                check_responses(bundle, network)
    if capture:
        from .capture import apply_delivery
        if stream:
            events = stream._delivery
            turns = list(stream.turns)
        else:
            events, turns = _capture_inputs(api, bundle.raw_records, inputs, issues)
            for name in before:
                if name.startswith("logs/client_responses/") and name.endswith(".json"):
                    data = read(name)
                    if not isinstance(data, dict) or Path(name).stem != data.get("call_id"):
                        issues.append(EvidenceIssue("invalid_client_identity", name))
                        continue
                    events.append({"file": name, "line": None, "raw": {"event": "client_response", "data": data}})
        recorded = None
        if builder_version >= 34:
            # The interceptor's record of every call, whatever became of its reply.
            network = source.network if source.reads_network else network_models(
                stream._wire if stream else indexed(wire), version=builder_version)
            recorded = {model["call_id"]: model for model in network if model.get("call_id")}
        apply_delivery(bundle, events, turns, require_client=not stream or stream.require_client,
                       decoded=stream._decoded if stream else None, wire=recorded)
        if not stream and run.get("status") in terminal:
            pending = bundle.delivery.metadata["pending_requests"]
            if pending:
                bundle.issues.append(EvidenceIssue(
                    "unconfirmed_client_delivery", "No complete client response for a recorded request",
                    [request["call_id"] for request in pending]))
        if stream and not bundle.delivery.timeline:
            return None
        _delivery_tools(bundle, source, agent_id, acp_sessions)
    if not stream:
        ensure_unchanged(bundle)
    return bundle


def _live_contexts(inputs, rows, stream):
    """Recover invocation identity from the worker before its request is stable."""
    pending = {item["folder"]: item["context"] for item in inputs if not item["request"]}
    for row in rows:
        raw = row["raw"]
        if raw.get("event") != "execution_start" or not row["file"].endswith("/framework.jsonl"):
            continue
        context = pending.get(row["file"].rsplit("/", 1)[0])
        data = raw["data"]
        if (not context or data.get("input_id") != context.get("input_id")
                or raw.get("run_id") not in (None, stream.run_id)
                or data.get("agent_id") not in (None, stream.agent_id)):
            continue
        invocation = data.get("invocation_id")
        if isinstance(invocation, str) and invocation:
            if context.get("invocation_id") not in (None, invocation):
                context["identity_conflicts"].append("invocation_id")
            else:
                context["invocation_id"] = invocation


def _capture_roots(bundle):
    """ACP lifecycle events name the host session. Updates can include children."""
    opened, prompted = set(), set()
    for event in bundle.native_events:
        data = event.get("data") or {}
        if event.get("event") == "session":
            sid = data.get("sessionId")
            if isinstance(sid, str) and sid:
                opened.add(sid)
        elif event.get("event") == "prompt_started":
            sid = data.get("session_id")
            if isinstance(sid, str) and sid:
                prompted.add(sid)
    # Multiple competing identities require a summary. Smaller historical
    # captures can contain only updates or a wire scope with one session.
    candidates = opened | prompted or bundle.delivery.sessions
    return candidates if len(candidates) == 1 else set()


def _delivery_tools(bundle, source, agent_id, sessions):
    """Attach protocol reports not already consumed by a native step source."""
    from agentbench.trajectory.association import merge

    if bundle.builder_version >= 32:
        bundle.delivery.sessions = _capture_roots(bundle)
    elif not any(item.get("acp_summary") for item in bundle.inputs):
        bundle.delivery.sessions.update(sessions)
    bundle.reply_steps = False
    tools = bundle.tools
    if not source.reads_network and bundle.native_events:
        adapter = create_tool_id_adapter(bundle.target, agent_id=agent_id, source=source.name,
                                         network=bundle.models, version=bundle.builder_version,
                                         native=bundle.native_events, tools=tools, live=bundle.streaming)
        merge(bundle.models, tools, [], bundle.native_events, tool_ids=adapter, version=bundle.builder_version)
    bundle.tools = [tool for tool in tools if tool.get("execution_status") != "not_observed"]
    for tool in bundle.tools:
        tool["capture_receipt"] = True
        tool.setdefault("sources", ["trace"])
