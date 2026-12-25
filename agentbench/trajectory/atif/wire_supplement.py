"""Unmatched request/response pairs, kept apart from attributed Agent steps."""
from collections import Counter
import json

from agentbench.observe.store import redact
from agentbench.observe.tool_links import compatible
from agentbench.trajectory.content import model_output
from .model_context import delta, visible


def wire_supplement(bundle, tool_sets=None, failed_requests=None):
    coverage = bundle.coverage.get("model_responses") or {}
    missing = set(coverage.get("unmatched_lines", []))
    name = coverage.get("file")
    failed_lines = (set(coverage.get("unverifiable_lines", []))
                    if failed_requests is not None and tool_sets is not None else set())
    if not (missing or failed_lines) or name not in bundle.snapshot:
        return []
    # Keep only pairs absent from the callback stream. A duplicate request or
    # response ID, a foreign run, or an incomplete pair cannot establish one.
    requests, responses = Counter(), Counter()
    wanted, invalid = {}, set()
    path = bundle.root / name
    with path.open(encoding="utf-8") as stream:
        for line, raw in enumerate(stream, 1):
            if not raw.strip():
                continue
            try:
                event = json.loads(raw)
            except ValueError:
                return []
            if not isinstance(event, dict) or event.get("event") not in ("llm_request", "llm_response"):
                continue
            data = event.get("data")
            if not isinstance(data, dict) or not isinstance(data.get("call_id"), str) or not data["call_id"]:
                continue
            rid = data["call_id"]
            if (event.get("run_id") != bundle.run.get("run_id") or data.get("truncated")
                    or not compatible(bundle.run, data) or not compatible(bundle.run, event)):
                invalid.add(rid)
            if event["event"] == "llm_request":
                requests[rid] += 1
            else:
                responses[rid] += 1
                if line in missing and data.get("status") == 200:
                    client = data.get("client_payload")
                    output = model_output(data.get("payload") if client is None else client)
                    wanted[rid] = (line, output, data.get("agent_id"), 200)
                elif line in failed_lines and type(data.get("status")) is int and 400 <= data["status"] < 600:
                    wanted[rid] = (line, None, data.get("agent_id"), data["status"])
    seen, pairs = set(), []
    with path.open(encoding="utf-8") as stream:
        for line, raw in enumerate(stream, 1):
            if not raw.strip():
                continue
            event = json.loads(raw)
            if not isinstance(event, dict) or event.get("event") != "llm_request":
                continue
            data = event.get("data")
            if not isinstance(data, dict) or not isinstance(data.get("call_id"), str):
                continue
            rid = data["call_id"]
            if rid in invalid or rid not in wanted or requests[rid] != 1 or responses[rid] != 1:
                continue
            end, output, agent, status = wanted[rid]
            payload = data.get("payload")
            if line >= end or agent != data.get("agent_id") or not isinstance(payload, dict):
                continue
            entry = {"call_id": rid, "evidence": [{"file": name, "line": n} for n in (line, end)]}
            if tool_sets is not None:
                tool_sets.attach(entry, payload.get("tools"))
            if output is None:
                # A rejected request tells us what was sent, not what a model saw.
                if "tools_ref" in entry:
                    failed_requests.append({**entry, "http_status": status})
                continue
            pairs.append({**entry, "owner": "unknown",
                          "model_input_delta": list(delta(payload, seen)),
                          "message": visible(output.get("text")),
                          "tool_calls": redact(output.get("tool_calls") or [])})
    return pairs
