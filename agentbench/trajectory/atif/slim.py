"""Reduce the validated ATIF derivation to the document stored beside the run.

The converter builds and validates a complete document that embeds every
record it used. The attempt directory already keeps those records, so the
stored document carries ATIF fields and pointers under ``extra.abb``.
File writers can externalize typed media after this projection.

A pointer is ``{"file": <path relative to the attempt directory>, "line":
<1-based line, or null for a whole JSON file>}``, the same relative-path
convention Harbor uses for media files beside a trajectory. Paths are the
artifact names the reader used; ``artifact_paths.artifact_file`` resolves them,
including the legacy layouts it supports. Consecutive lines in a file can
also use inclusive line_start and line_end bounds.

Each position of the document has one table below. A rule receives the stored
key, its value and the shared context, and returns the entries to store in its
place (an empty dict drops it). Every ``extra.abb`` key must have an entry: an
unlisted key fails the export, so storing new data is a deliberate decision.
"""
from copy import deepcopy
from functools import cache

from agentbench.trajectory.integrations.vibe_blog import prompt_adapter


def compact_pointers(refs):
    """Coalesce adjacent ascending lines only. Do not reorder evidence."""
    result = []
    for ref in refs:
        line = ref.get("line")
        if (result and set(ref) == {"file", "line"} and type(line) is int and line > 1
                and result[-1].get("file") == ref["file"]):
            prev = result[-1]
            if set(prev) == {"file", "line"} and type(prev["line"]) is int and prev["line"] == line - 1:
                result[-1] = {"file": ref["file"], "line_start": prev["line"], "line_end": line}
                continue
            if set(prev) == {"file", "line_start", "line_end"} and prev["line_end"] == line - 1:
                result[-1] = {**prev, "line_end": line}
                continue
        result.append(ref)
    return result


def _bounds(ref):
    start, end = ref.get("line_start"), ref.get("line_end")
    if type(start) is not int or type(end) is not int or not 1 <= start <= end:
        raise ValueError(f"Invalid evidence line range: {ref}")
    return start, end


def iter_pointers(refs):
    """Read both historical single-line pointers and stored inclusive ranges."""
    for ref in refs:
        if "line_start" in ref or "line_end" in ref:
            start, end = _bounds(ref)
            for line in range(start, end + 1):
                yield {"file": ref["file"], "line": line}
        else:
            yield ref


def evidence_owners(document):
    """Only ABB-owned lists. Tool schemas, arguments and message data are opaque."""
    for position, target, _ in _positions(document):
        abb = (target.get("extra") or {}).get("abb") or {}
        if isinstance(abb.get("evidence"), list):
            yield abb
        if position == "step":
            yield from abb.get("acp_deliveries", ())
        if position == "trajectory":
            for key in ("issues", "delegation_facts", "unassigned_records", "unassigned_model_calls",
                        "failed_tool_requests", "pending_requests", "failed_requests", "span_links",
                        "unconfirmed_replies"):
                for entry in abb.get(key) or ():
                    if isinstance(entry, dict) and isinstance(entry.get("evidence"), list):
                        yield entry


def pointers(refs):
    """Recorded evidence references as pointers, without repeats."""
    seen, result = set(), []
    for ref in refs or []:
        pointer = (ref["file"], ref.get("line"))
        if pointer not in seen:
            seen.add(pointer)
            result.append({"file": pointer[0], "line": pointer[1]})
    return result


def keep(key, value, context):
    return {key: value}


def drop(key, value, context):
    return {}


def as_pointers(key, value, context):
    return {key: pointers(value)}


def acp_deliveries(key, value, context):
    return {key: [{**item, "evidence": pointers(item["evidence"])} for item in value]}


def _present(**values):
    return {key: value for key, value in values.items() if value is not None}


def execution(key, value, context):
    # The key identifies the execution and leads back to its run; the name and
    # parent are already the trajectory's agent name and nesting.
    return {key: {"key": value["key"], "status": value["status"]}}


def provenance(key, value, context):
    return {key: _present(builder_version=value["builder_version"], harbor=value.get("harbor"))}


def issues(key, value, context):
    stored = []
    for issue in value:
        ids = issue.get("record_ids") or []
        found = [pointer for rid in ids for pointer in context["records"].get(rid, [])]
        unresolved = [rid for rid in ids if rid not in context["records"]]
        stored.append({"code": issue["code"], "message": issue["message"],
                       **({"evidence": pointers(found)} if found else {}),
                       **({"subjects": unresolved} if unresolved else {})})
    return {key: stored}


def unassigned_records(key, value, context):
    return {key: [{**_present(kind=record.get("kind"), source=record.get("source"),
                              tools_ref=record.get("tools_ref"),
                              tool_name=record.get("tool_name"), tool_call_id=record.get("tool_call_id"),
                              timestamp=record.get("timestamp")),
                   "evidence": context["records"][record["id"]]} for record in value]}


def delegation_facts(key, value, context):
    return {key: [{**fact, "evidence": pointers(fact.get("evidence"))} for fact in value]}


def model_record(key, value, context):
    if value.get("delivery") is not None:
        return {k: v for k, v in value["delivery"].items() if k != "sources"}
    return {"evidence": context["records"][value["id"]],
            **_present(native_observation=value.get("native_observation"),
                       reply_evidence=value.get("reply_evidence"),
                       context_operation=value.get("context_operation"),
                       context_update=value.get("context_update"),
                       prompt_transform=value.get("prompt_transform"),
                       delivery_transform=value.get("delivery_transform"))}


def tool_execution(key, value, context):
    extra = {}
    if value.get("capture_receipt"):
        extra = _present(sources=value.get("sources"), reported_chars=value.get("reported_chars"))
    return {"evidence": context["records"][value["id"]], **extra,
            **_present(execution_status=value.get("execution_status"),
                       reported_statuses=value.get("reported_statuses"),
                       acp_tool_call_id=value.get("acp_tool_call_id"),
                       tool_id_protocol=value.get("tool_id_protocol"),
                       nested_under_span=value.get("nested_under_span"),
                       parent_tool_call_id=value.get("parent_tool_call_id"),
                       nested_arguments=value.get("nested_arguments"),
                       output_source=value.get("output_source"),
                       output_observed_at=value.get("output_observed_at"),
                       executed_arguments=value.get("executed_arguments"),
                       wire_terminal_failure=value.get("wire_terminal_failure"),
                       reported_duration_ms=value.get("reported_duration_ms"),
                       reported_at=value.get("reported_at"),
                       started_at=None if value.get("reported_at") else value.get("started_at") or value.get("timestamp"),
                       ended_at=value.get("ended_at"))}


def standalone_tool_execution(key, value, context):
    # A linked result already has its call on the model step. A standalone
    # result needs its own tool name and ID to locate the original execution.
    return {**tool_execution(key, value, context),
            **_present(tool_name=value.get("tool_name"), tool_call_id=value.get("tool_call_id"))}


def invocation(key, value, context):
    from agentbench.observe.input_artifacts import request_paths
    folder = value["folder"]
    record = value.get("record") or {}
    # The same order the reader follows: the Input record, else the request
    # it was recovered from.
    candidates = [f"{folder}/input.json", *request_paths(folder)]
    found = next((name for name in candidates if context["exists"](name)), candidates[0])
    return {**_present(input_id=record.get("input_id")), "evidence": [{"file": found, "line": None}]}


def execution_start(key, value, context):
    return {"execution_started_at": value.get("start_time")}


# Root and embedded child trajectories.
DOCUMENT = {
    "delivery": drop,
    "span_links": keep,
    "execution": execution,
    "source": keep,                   # the step source that read the records
    "coverage": keep,                 # capture status and background evidence pointers
    "version_missing_reason": keep,
    "provenance": provenance,
    "issues": issues,
    "unassigned_records": unassigned_records,
    "delegation_facts": delegation_facts,
    "unassigned_model_calls": keep,
    "tool_sets": keep,
    "failed_tool_requests": keep,
    "raw_records": drop,              # the attempt directory holds every record
    "invocations": drop,              # steps/NNNN/{input,request,result}.json
    "native_events": drop,            # steps/NNNN/acp-events.jsonl
    "unassigned_agent_spans": drop,   # otel/spans.jsonl
    "auxiliary_artifacts": drop,      # otel/status.json and similar files
}

STEP = {
    "record_ids": drop,               # replaced by the evidence pointers
    "model_record": model_record,
    "turn": keep,
    "role": keep,
    "call_id": keep,
    "event_id": keep,
    "capture": keep,                  # explicit intervention evidence on the delivered step
    "timing": keep,
    "model_input_delta": keep,
    "tools_ref": keep,
    "invocation": invocation,
    "execution_start": execution_start,
    "evidence": as_pointers,
    "acp_deliveries": acp_deliveries, # matched client presentations of the model text
    "kind": keep,
    "association": keep,
    "turn_evidence": keep,
    "result_source": keep,
    "marks": keep,                    # reviewer marks: reason and time (see marks.py)
    "sources": keep,                  # which of network / trace / acp recorded the step
    "owner": keep,                    # "unknown": no execution could be shown to own the step
    "terminal_failure": keep,
    "malformed_tool_calls": keep,     # recorded tool calls that ATIF arguments cannot hold
}

TOOL_CALL = {
    "sources": keep,                  # which of trace / acp recorded the call's execution
    "kind": keep,
    "evidence": as_pointers,
    "model_result_refs": keep,
    "message_index": keep,            # zero-based position of the tool message in the cited request
}

OBSERVATION_RESULT = {
    "record_ids": drop,
    "tool_execution": tool_execution,
}

STANDALONE_RESULT = {**OBSERVATION_RESULT, "tool_execution": standalone_tool_execution}

METRICS = {
    "recorded_usage": drop,           # the official metrics carry the counts
}

FINAL_METRICS = {
    "metrics_scope": keep,
    "unknown_model_usage": keep,
}


def _trajectories(document):
    yield document
    for child in document.get("subagent_trajectories") or []:
        yield from _trajectories(child)


def _positions(document):
    """Every object that may carry ``extra``, with the table that governs it."""
    for trajectory in _trajectories(document):
        yield "trajectory", trajectory, DOCUMENT
        yield "agent", trajectory.get("agent") or {}, {}
        yield "final_metrics", trajectory.get("final_metrics") or {}, FINAL_METRICS
        for step in trajectory.get("steps") or []:
            yield "step", step, STEP
            yield "metrics", step.get("metrics") or {}, METRICS
            for call in step.get("tool_calls") or []:
                yield "tool_call", call, TOOL_CALL
            for result in (step.get("observation") or {}).get("results") or []:
                yield "observation_result", result, OBSERVATION_RESULT if result.get("source_call_id") else STANDALONE_RESULT
                for ref in result.get("subagent_trajectory_ref") or []:
                    yield "subagent_trajectory_ref", ref, {}


def _records(document):
    """Evidence pointers of every converted record, by record id."""
    found = {}
    for trajectory in _trajectories(document):
        abb = (trajectory.get("extra") or {}).get("abb") or {}
        for record in abb.get("unassigned_records") or []:
            found[record["id"]] = record
        for step in trajectory.get("steps") or []:
            step_abb = (step.get("extra") or {}).get("abb") or {}
            if "model_record" in step_abb:
                found[step_abb["model_record"]["id"]] = step_abb["model_record"]
            for result in (step.get("observation") or {}).get("results") or []:
                tool = ((result.get("extra") or {}).get("abb") or {}).get("tool_execution")
                if tool is not None:
                    found[tool["id"]] = tool
    return {rid: pointers(record.get("evidence")) for rid, record in found.items()}


def _resolver(directory):
    from agentbench.observe.artifact_paths import artifact_file

    @cache
    def resolve(relative):
        try:
            return artifact_file(directory, relative)
        except (FileNotFoundError, ValueError):
            return None
    return resolve


def slim(document, directory=None):
    """Return the stored form of a complete ATIF document (a JSON dict).

    ``directory`` is the attempt the document was built from; it only decides
    which recorded file an Input pointer names.
    """
    # Borrow the full evidence payloads read-only while projecting them.
    # Clone the document structure now, and only the retained metadata below.
    # Raw model streams and native events can dwarf the stored trajectory.
    extras = {id(target["extra"]): target["extra"] for _, target, _ in _positions(document)
              if target.get("extra") is not None}
    document = deepcopy(document, extras)
    resolve = _resolver(directory) if directory is not None else None
    context = {"records": _records(document),
               "exists": (lambda name: resolve(name) is not None) if resolve else (lambda name: False)}
    for position, target, table in _positions(document):
        extra = target.get("extra")
        if extra is None:
            continue
        unknown = sorted(set(extra) - {"abb"})
        if unknown:
            raise ValueError(f"{position}.extra has keys outside the ABB namespace: {unknown}")
        stored = {}
        for key, value in extra["abb"].items():
            if key not in table:
                raise ValueError(f"{position}.extra.abb.{key} has no storage rule in slim.py")
            for name, entry in table[key](key, value, context).items():
                if name in stored:
                    raise ValueError(f"{position}.extra.abb.{name} is produced by two storage rules")
                stored[name] = entry
        delivery = extra["abb"].get("delivery")
        if delivery is not None:
            stored["issues"] = delivery.get("issues", []) + stored.get("issues", [])
            stored.update({k: v for k, v in delivery.items() if k != "issues"})
            for reduced, original in zip(stored["unassigned_records"], extra["abb"]["unassigned_records"]):
                if original.get("outputs") is not None:
                    from .contracts import text
                    reduced["content"] = text(original["outputs"])
        if stored:
            target["extra"] = {"abb": deepcopy(stored)}
        else:
            del target["extra"]
    for owner in evidence_owners(document):
        owner["evidence"] = compact_pointers(owner["evidence"])
    version = document.get("extra", {}).get("abb", {}).get("provenance", {}).get("builder_version", 0)
    adapt = prompt_adapter(document.get("agent", {}).get("name"), version)
    if adapt:
        adapt(document)
    return document


def _all_pointers(node):
    if isinstance(node, dict):
        if isinstance(node.get("file"), str) and (set(node) == {"file", "line"} or
                ("line_start" in node or "line_end" in node) and set(node) <= {"file", "line_start", "line_end"}):
            yield node
            return
        for value in node.values():
            yield from _all_pointers(value)
    elif isinstance(node, list):
        for value in node:
            yield from _all_pointers(value)


def check_pointers(document, directory):
    """Every pointer must open a file inside the attempt directory and, for a
    line, a line that file has."""
    resolve = _resolver(directory)
    lines = {}
    for position, target, _ in _positions(document):
        extra = target.get("extra")
        if position == "trajectory" and extra and "tool_sets" in extra.get("abb", {}):
            # A tool schema may contain literal examples with file and line fields.
            extra = {"abb": {k: v for k, v in extra["abb"].items() if k != "tool_sets"}}
        for pointer in _all_pointers(extra):
            path = resolve(pointer["file"])
            if path is None or not path.is_file():
                raise ValueError(f"{position} points to a missing evidence file: {pointer['file']}")
            line = pointer["line"] if "line" in pointer else _bounds(pointer)[1]
            if line is None:
                continue
            if path not in lines:
                with path.open("rb") as stream:
                    lines[path] = sum(1 for _ in stream)
            if type(line) is not int or not 1 <= line <= lines[path]:
                raise ValueError(f"{position} points past the end of {pointer['file']}: line {line}")


def stored_document(document, directory, *, media_root=None, secrets=None):
    """The validated stored form of a complete document built from ``directory``."""
    from harbor.models.trajectories import Trajectory
    stored = slim(document.to_json_dict() if hasattr(document, "to_json_dict") else document, directory)
    from .tool_sets import check_tool_sets
    check_tool_sets(stored)
    if directory is not None:
        check_pointers(stored, directory)
    if media_root is not None:
        from .media import externalize_media
        externalize_media(stored, media_root, secrets=secrets)
    Trajectory.model_validate(stored)
    return stored
