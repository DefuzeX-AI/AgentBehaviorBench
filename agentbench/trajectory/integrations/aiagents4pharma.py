"""Talk2BioModels returns LangGraph Commands with an injected ToolMessage ID."""
from collections import Counter, defaultdict

from agentbench.observe.tool_links import compatible
from .receipts import same


def command_adapter(agent_id, version):
    return bind if version >= 15 and agent_id == "aiagents4pharma" else None


def _message(value):
    if not isinstance(value, dict) or not isinstance(value.get("messages"), list):
        return None
    messages = [m for m in value["messages"] if isinstance(m, dict) and m.get("type") == "tool"]
    return messages[0] if len(messages) == 1 else None


def bind(models, tools, spans, results):
    """Resolve a Command, or a failed tool's sole parent ToolNode error receipt."""
    calls = defaultdict(list)
    for model in models:
        for call in model["output"].get("tool_calls") or []:
            if isinstance(call.get("id"), str):
                calls[call["id"]].append((model, call))
    siblings = Counter(spans[t["span"]]["parent"] for t in tools if t.get("span") in spans)
    for tool in tools:
        if tool.get("tool_call_id") or tool.get("span") not in spans:
            continue
        parent = spans.get(spans[tool["span"]]["parent"])
        output = tool.get("outputs")
        if tool.get("execution_status") not in ("succeeded", "error"):
            continue
        error = tool["execution_status"] == "error"
        if error:
            if (output is not None or not parent or parent["name"] != "tools"
                    or siblings[parent["id"]] != 1 or not compatible(tool, parent)):
                continue
            message = _message(results.get(parent["id"]))
        else:
            message = _message(output.get("update")) if isinstance(output, dict) else None
        if not message or message.get("status") != ("error" if error else "success"):
            continue
        cid = message.get("tool_call_id")
        if not isinstance(cid, str) or not cid or len(calls[cid]) != 1:
            continue
        model, call = calls[cid][0]
        arguments = tool.get("input_arguments")
        if (not compatible(model, tool) or tool["tool_name"] != call["name"]
                or message.get("name") not in (call["name"], None)
                or not isinstance(arguments, dict)
                or not same(call["arguments"], {k: v for k, v in arguments.items() if k != "state"})):
            continue
        tool["tool_call_id"] = cid
        tool["tool_id_protocol"] = "langgraph_tool_error" if error else "langgraph_command"
        if error:
            tool["evidence"].extend(parent["evidence"])
