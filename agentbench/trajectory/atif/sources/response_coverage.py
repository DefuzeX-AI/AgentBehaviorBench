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


def _layout(messages, tools):
    # Callback adapters can rewrite assistant proposals and tool responses.
    # Require identical instructions and user messages as well as the full list.
    return stable_id([(i, m["role"], m.get("content")) for i, m in enumerate(messages)
                      if isinstance(m, dict) and m.get("role") in ("system", "developer", "user")], tools)


def _split_declarations(models, observed):
    """Some callback serializers append definitions as anonymous tool messages.

    Recognize only an entire suffix independently recorded as the tools array
    of a request with that layout. Never consume an identified tool result.
    """
    for model in models:
        request = model["input"]
        messages = request.get("messages")
        if "tools" in request or not isinstance(messages, list) or model.get("identity_conflicts"):
            continue
        matches = []
        for count in observed.get(len(messages), {}):
            suffix = messages[-count:]
            if not all(isinstance(m, dict) and set(m) == {"role", "content"} and m["role"] == "tool"
                       and isinstance(m["content"], dict) for m in suffix):
                continue
            tools = [m["content"] for m in suffix]
            if _layout(messages[:-count], tools) in observed[len(messages)][count]:
                matches.append(tools)
        if len(matches) == 1:
            tools, = matches
            model["input"] = {**request, "messages": messages[:-len(tools)], "tools": tools}


def check_responses(bundle, path, *, records=None):
    if records is None and not path.is_file():
        return
    available = Counter(_key(m.get("client_output") or m["output"]) for m in bundle.models)
    missing, unknown = [], []
    matched = 0
    inventories = {}
    if records is None:
        name = path.relative_to(bundle.root).as_posix()
        def events():
            with path.open(encoding="utf-8") as stream:
                for index, line in enumerate(stream, 1):
                    if line.strip():
                        try:
                            yield index, json.loads(line)
                        except ValueError:
                            yield index, None
    else:
        name = next((r["file"] for r in records if r["file"].endswith("network.jsonl")), None)
        if not name:
            return
        def events():
            return ((r["line"], r["raw"]) for r in records if r["file"] == name)
    for number, event in events():
        try:
            if (bundle.builder_version >= 29 and event.get("event") == "llm_request"
                    and event.get("run_id") == bundle.run.get("run_id")):
                data = event.get("data")
                request = data.get("payload") if isinstance(data, dict) else None
                if isinstance(request, dict) and not data.get("truncated"):
                    tools, messages = request.get("tools"), request.get("messages")
                    if isinstance(tools, list) and tools and isinstance(messages, list):
                        sizes = inventories.setdefault(len(messages) + len(tools), {})
                        sizes.setdefault(len(tools), set()).add(_layout(messages, tools))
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
    if inventories:
        _split_declarations(bundle.models, inventories)
    bundle.coverage["model_responses"] = {
        "file": name, "matched": matched,
        "unmatched_lines": missing, "unverifiable_lines": unknown, "model_records": len(bundle.models),
    }
    if missing or unknown:
        bundle.issues.append(EvidenceIssue("model_response_gap",
            f"{len(missing)} responses absent from observed models, {len(unknown)} unverifiable network records"))
