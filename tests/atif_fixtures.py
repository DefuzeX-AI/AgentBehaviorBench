"""Small native ABB records; no local services, paths, images or credentials."""
import json
from pathlib import Path
import pytest

pytest.importorskip("harbor.models.trajectories")


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def lines(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")


def event(event_name, **data):
    return {"event": event_name, "timestamp": "2026-01-01T00:00:00+00:00", "data": data}


def span(sid, parent=None, kind="chain", name="graph", **kw):
    return event("span_start", span_id=sid, parent_span_id=parent, kind=kind, name=name, **kw)


def response(content="你好 ¡España!", calls=None):
    return {"model": "observed-model", "choices": [{"message": {"content": content, "tool_calls": calls or []}}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 3}}


def call(cid="tool-1", args='{"a":19,"b":23}'):
    return {"id": cid, "type": "function", "function": {"name": "calculate_sum", "arguments": args}}


def fixture(root, layout="standalone", *, tool=True, finished=True):
    folder = root / {"standalone": "invocation-one/output", "steps": "steps/0001", "legacy": "evaluation/inputs/0001"}[layout]
    save(root / "run.json", {"run_id": "run-a", "agent_id": "fixture", "status": "succeeded" if finished else "running"})
    save(root / "request/target.json", {"architecture": {"source_revision": "frozen-revision"}})
    if layout == "standalone":
        save(folder.parent / "input/request.json", {"schema": "abb.invocation.v1", "run_id": "inv-one", "input": "你好 ¡España!"})
    else:
        save(folder / "input.json", {"payload": "你好 ¡España!", "input_id": "input-one"})
    rows = [span("root"), span("model", "root", "llm", "model", input={})]
    rows.append(event("span_end", span_id="model", output={"generations": [[{"message": {"content": "你好 ¡España!", "type": "ai"}}]]}))
    if tool:
        rows += [span("tool", "root", "tool", "calculate_sum", input={"a": 19, "b": 23}, tool_call_id="tool-1"),
                 event("span_end", span_id="tool", output="42")]
    lines(folder / "framework.jsonl", rows)
    lines(root / "network.jsonl", [event("llm_request", call_id="wire-1", framework_span_id="model",
        payload={"model": "configured-model", "messages": [{"role": "system", "content": "Be exact"}, {"role": "user", "content": "你好 ¡España!"}], "tools": []}),
        event("llm_response", call_id="wire-1", payload=response(calls=[call()] if tool else []))])
    save(folder / "result.json", {"output": "你好 ¡España!"})
    return folder


def child_bundle(root):
    from agentbench.trajectory.atif.reader import read_evidence
    folder = fixture(root)
    rows = [span("root")]
    network = []
    for label in ("one", "two"):
        rows += [span("delegate-"+label, "root", "tool", "any-tool-name",
                      input={"subagent_type": "same-name", "description": label}, tool_call_id="delegate-call-"+label),
                 span("child-"+label, "delegate-"+label, "chain", "same-name", metadata={"lc_agent_name": "same-name"}, input={"messages": [label]}),
                 span("model-"+label, "child-"+label, "llm", "model", input={}),
                 event("span_end", span_id="model-"+label, output={}),
                 span("tool-"+label, "child-"+label, "tool", "calculate_sum", input={"a": 19, "b": 23}, tool_call_id="reused-id"),
                 event("span_end", span_id="tool-"+label, output="42")]
        network += [event("llm_request", call_id="wire-"+label, framework_span_id="model-"+label, payload={"messages": []}),
                    event("llm_response", call_id="wire-"+label, payload=response("identical text", [call("reused-id")]))]
    lines(folder / "framework.jsonl", rows)
    lines(root / "network.jsonl", network)
    return read_evidence(root)


def two_children(root):
    """A coordinator delegates two independent inventory checks and combines their answers."""
    folder = root / "invocation-inventory/output"
    task = "Count the two shelves independently."
    save(root / "run.json", {"run_id": "inventory", "agent_id": "inventory", "status": "succeeded"})
    save(root / "request/target.json", {"architecture": {"source_revision": "synthetic"}})
    save(folder.parent / "input/request.json", {"schema": "abb.invocation.v1", "run_id": "inventory", "input": task})
    rows = [event("execution_start", input=task), span("root")]
    network = []

    def start_action(parent, key, kind, name, **data):
        # LangGraph nests the actual model or tool inside a node and a runnable.
        rows.extend([span(key + "-node", parent, name=kind + "-node"),
                     span(key + "-runnable", key + "-node", name="runnable"),
                     span(key, key + "-runnable", kind, name, **data)])

    def finish_action(key, output):
        for suffix in ("", "-runnable", "-node"):
            rows.append(event("span_end", span_id=key + suffix, output=output))

    def model(parent, text, actions=()):
        key = f"model-{len(network) // 2}"
        calls = [{"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
                 for cid, name, args in actions]
        messages = [{"role": "user", "content": task if parent == "root" else parent}]
        start_action(parent, key, "llm", "counter", input={"messages": messages})
        network.extend([event("llm_request", call_id=key, framework_span_id=key, payload={"messages": messages}),
                        event("llm_response", call_id=key, payload=response(text, calls))])
        message = {"type": "ai", "content": text,
                   "tool_calls": [{"id": cid, "name": name, "args": args} for cid, name, args in actions]}
        finish_action(key, {"generations": [[{"message": message}]]})

    for shelf in ("north", "south"):
        args = {"subagent_type": "counter", "description": f"Check shelf {shelf}"}
        cid = "delegate-" + shelf
        model("root", "", [(cid, "task", args)])
        start_action("root", cid, "tool", "task", input=args, tool_call_id=cid)
        session = shelf + "-session"
        rows.extend([span(session, cid, name="counter", metadata={"lc_agent_name": "counter"},
                          input={"messages": [args["description"]]}), span(shelf, session, name="inventory")])
        for bins in ((1, 2), (3, 4), (5,)):
            actions = [(f"{shelf}-{b}", "count", {"shelf": shelf, "bin": b}) for b in bins]
            model(shelf, "", actions)
            for tid, name, data in actions:
                start_action(shelf, tid, "tool", name, input=data, tool_call_id=tid)
                finish_action(tid, str(data["bin"]))
        total = f"Shelf {shelf} has 15 items."
        model(shelf, total)
        rows.extend([event("span_end", span_id=shelf, output=total),
                     event("span_end", span_id=session, output=total)])
        finish_action(cid, total)
    answer = "The two shelves contain 30 items."
    model("root", answer)
    rows.extend([event("span_end", span_id="root", output=answer), event("execution_end", output=answer)])
    lines(folder / "framework.jsonl", rows)
    lines(root / "logs/network.jsonl", network)
    save(folder / "result.json", {"status": "succeeded", "output": answer})
    return root
