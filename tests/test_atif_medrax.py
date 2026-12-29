"""MedRAX wraps args-only tool invocations in an execute node with named ToolMessages."""
from copy import deepcopy

import pytest

from agentbench.trajectory.atif.export import build_export
from agentbench.trajectory.atif.hierarchy import resolve_hierarchy
from agentbench.trajectory.atif.reader import read_evidence
from agentbench.trajectory.atif.slim import iter_pointers, stored_document
from tests.atif_fixtures import event, lines, save, span


def recorded(root, case):
    agent = "other" if case == "other" else "medrax"
    save(root / "run.json", dict(run_id="r", agent_id=agent, status="succeeded"))
    save(root / "request/target.json", {"runtime": {"framework": "langgraph"},
                                         "architecture": {"source_revision": "fixture-rev"}})
    step = root / "steps/0001"
    save(step / "input.json", dict(payload="Check the example", input_id="in"))
    args = {"image_path": "sample.jpg", "flag": True}
    calls = [dict(id=cid, name=name, args=args, type="tool_call")
             for cid, name in [("a", "classify"), ("b", "show")]]
    if case == "duplicate_id":
        calls[1]["id"] = "a"
    if case == "duplicate_arguments":
        calls[1]["name"] = "classify"
    message = dict(type="ai", id="answer", content="", tool_calls=calls)
    dispatched = deepcopy(message)
    replies = [dict(type="tool", name=c["name"], args=dict(args), status="success",
                    tool_call_id=c["id"], content=text) for c, text in zip(calls, [
                        "({'label': 0.25}, {'ok': True})", "({'size': (10, 10)}, {'ok': True})"])]
    if case == "message":
        dispatched["id"] = "stale"
    elif case == "wrong_name":
        replies[0]["name"] = "show"
    elif case == "wrong_args":
        replies[0]["args"]["image_path"] = "wrong.jpg"
    elif case == "type_change":
        replies[0]["args"]["flag"] = 1
    elif case == "wrong_output":
        replies[0]["content"] = "({'label': 0.9}, {'ok': True})"
    elif case == "malformed":
        replies[0]["content"] = "not a tuple"
    elif case == "duplicate_result":
        replies.append(deepcopy(replies[0]))
    elif case == "missing_result":
        replies.pop(0)
    elif case == "error":
        replies[0]["status"] = "error"

    def end(sid, output):
        return event("span_end", span_id=sid, output=output)

    rows = [span("root"), span("p", "root", name="process"),
            span("llm", "p", "llm", "model", input={}),
            end("llm", {"generations": [[{"message": message}]]}), end("p", {"messages": [message]}),
            span("e", "root", name="execute", input={"messages": [dispatched]})]
    first = span("one", "e" if case != "parent" else "root", "tool", "classify", input=args)
    if case == "native":
        first["data"]["tool_call_id"] = "existing"
    if case != "missing_child":
        rows.extend([first, end("one", [{"label": {"type": "float32", "value": "0.25"}}, {"ok": True}])])
    if case == "duplicate_child":
        rows.extend([span("extra", "e", "tool", "classify", input=args), end("extra", "other")])
    rows.extend([span("two", "e", "tool", "show", input=args),
                 end("two", [{"size": [10, 10]}, {"ok": True}]),
                 end("e", {"messages": list(reversed(replies))}), end("root", {})])
    for row in rows:
        data = row["data"]
        data.update(input_id="in", invocation_id="x" if case != "scope" or data["span_id"] != "one" else "y")
    lines(step / "framework.jsonl", rows)


def test_medrax_links_by_identity_and_preserves_history(tmp_path):
    recorded(tmp_path, "ok")
    result, bundle = build_export(tmp_path)
    assert result.validation["status"] == "complete"
    assert result.validation["tool_evidence"] == {"exact": 2}
    doc = stored_document(result.document, bundle.root)
    step = next(s for s in doc["steps"] if s.get("tool_calls"))
    assert [t["tool_call_id"] for t in step["tool_calls"]] == ["a", "b"]
    receipts = step["observation"]["results"]
    assert [r["source_call_id"] for r in receipts] == ["a", "b"]
    assert all(r["extra"]["abb"]["tool_id_protocol"] == "medrax_execute" for r in receipts)
    assert {r["line"] for r in iter_pointers(receipts[0]["extra"]["abb"]["evidence"])} == {6, 7, 8, 11}
    old = read_evidence(tmp_path, builder_version=26)
    assert all(not t["tool_call_id"] for t in old.tools)
    assert all(not t["raw_records"][0]["data"].get("tool_call_id") for t in bundle.tools)


@pytest.mark.parametrize("case", [
    "other", "message", "parent", "scope", "native", "error", "malformed", "wrong_output",
    "type_change", "wrong_args", "wrong_name", "duplicate_result", "duplicate_id", "duplicate_arguments",
    "duplicate_child", "missing_result", "missing_child",
])
def test_medrax_rejects_unproven_identity(tmp_path, case):
    recorded(tmp_path, case)
    bundle = read_evidence(tmp_path)
    assert not any(t["tool_call_id"] == "a" for t in bundle.tools)
    if case == "native":
        assert any(t["tool_call_id"] == "existing" and t["tool_name"] == "classify" for t in bundle.tools)
    assert any(i.code.startswith("tool_") for i in resolve_hierarchy(bundle).issues)
