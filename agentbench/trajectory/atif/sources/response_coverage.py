"""Check callback coverage without assigning wire events to inferred spans."""
from collections import Counter
import json

from agentbench.trajectory.content import model_output
from ..contracts import EvidenceIssue, stable_id


def _key(output):
    calls = [(c.get("id"), c.get("name"), c.get("arguments")) for c in output.get("tool_calls") or []]
    text = output.get("text")
    # LangChain can split the reply into typed content blocks. Compare the
    # visible text only, just as for the separate OpenAI reasoning field.
    # Never discard an unknown content type or treat reasoning as a reply.
    if isinstance(text, list) and all(isinstance(block, dict) and (
            block.get("type") == "text" and isinstance(block.get("text"), str)
            or block.get("type") == "reasoning" and isinstance(block.get("reasoning"), str)
            ) for block in text):
        text = "".join(block["text"] for block in text if block["type"] == "text")
    if text is None and calls:
        text = ""
    if isinstance(text, str) and (text or calls):
        return stable_id(text, calls)


def check_responses(bundle, path):
    if not path.is_file():
        return
    available = Counter(_key(m.get("client_output") or m["output"]) for m in bundle.models)
    missing, unknown = [], []
    matched = 0
    with path.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                event = json.loads(line)
                if event.get("event") != "llm_response":
                    continue
                data = event["data"]
                payload = data.get("client_payload")
                key = _key(model_output(payload if payload is not None else data.get("payload")))
            except (AttributeError, KeyError, TypeError, ValueError):
                key = None
            if key is None:
                unknown.append(number)
            elif available[key]:
                available[key] -= 1
                matched += 1
            else:
                missing.append(number)
    bundle.coverage["model_responses"] = {
        "file": path.relative_to(bundle.root).as_posix(), "matched": matched,
        "unmatched_lines": missing, "unverifiable_lines": unknown, "model_records": len(bundle.models),
    }
    if missing or unknown:
        bundle.issues.append(EvidenceIssue("model_response_gap",
            f"{len(missing)} responses absent from observed models, {len(unknown)} unverifiable network records"))
