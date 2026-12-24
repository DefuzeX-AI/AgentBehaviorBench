"""Execution projections for ACP bridges that emit separate approval cards."""
from pathlib import PurePosixPath

from . import decode_json


def hermes_history(request, call):
    """Responses stores the original call and its output as two typed input items."""
    payload = request.get("payload")
    items = payload.get("input") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return False
    rows = [r for r in items if isinstance(r, dict) and r.get("call_id") == call["id"]]
    return (len(rows) == 2 and rows[0].get("type") == "function_call"
            and rows[0].get("name") == call["name"]
            and decode_json(rows[0].get("arguments")) == call["arguments"]
            and rows[1].get("type") == "function_call_output" and rows[1].get("output") is not None)


def hermes(name, args, update, history):
    # acp_adapter/tools.py: the execution has a UUID separate from edit-approval-N.
    start = update["start"]
    if not history or not update.get("content"):
        return False
    if name == "terminal" and set(args) == {"command"} and isinstance(args["command"], str):
        text = "$ " + args["command"]
        kind = "execute"
    elif name in ("read_file", "write_file") and isinstance(args.get("path"), str):
        path = args["path"]
        if start.get("locations") != [{"path": path}]:
            return False
        if name == "read_file":
            return (set(args) == {"path"} and start.get("kind") == "read"
                    and start.get("title") == f"read_file: {PurePosixPath(path).name}")
        if (set(args) != {"path", "content"} or not isinstance(args["content"], str)
                or start.get("title") != f"write_file: {path}"
                or update.get("approved") != {"tool": name, "arguments": args}):
            return False
        kind = "edit"
        text = f"Preparing write to {path}. Approval prompt shows the diff."
    else:
        return False
    return start.get("kind") == kind and start.get("content") == [
        {"type": "content", "content": {"type": "text", "text": text}}]


def dirac(name, args, update, history):
    # cli/src/agent/taskMessageBridge.ts: only the actual execution card has
    # the diff transition, exit code or explicit respond payload below.
    start = update["start"]
    output = update.get("rawOutput")
    if not isinstance(output, dict) or update.get("status") != "completed":
        return False
    if name == "respond":
        return (set(args) == {"operation", "text"} and args["operation"] == "complete"
                and start.get("rawInput") == {"tool": name, **args} and bool(output.get("body")))
    if not history:
        return False
    if name == "write_to_file" and set(args) == {"path", "content"}:
        diffs = start.get("content")
        return (start.get("kind") == "edit" and start.get("title") == f"Writing {args['path']}"
                and update.get("title") == f"Wrote {args['path']}" and update.get("approved") == args
                and isinstance(diffs, list) and len(diffs) == 1 and isinstance(diffs[0], dict)
                and diffs[0].get("type") == "diff" and diffs[0].get("path") == args["path"]
                and diffs[0].get("newText") == args["content"] and bool(output.get("body")))
    if name == "execute_command" and set(args) == {"commands"}:
        raw = start.get("rawInput")
        return (isinstance(raw, dict) and isinstance(raw.get("command"), str)
                and args["commands"] == [raw["command"]] and start.get("kind") == "execute"
                and update.get("approved") == {"commands": [raw]} and update.get("rawInput") == raw
                and type(output.get("exitCode")) is int and output.get("userRejected") is False)
    return False
