"""Vibe-Blog shares long passages only in the stored model input."""
from copy import deepcopy

from agentbench.trajectory.atif import TraceBuffer, generate_trajectory
from agentbench.trajectory.atif.reader import read_evidence
from agentbench.trajectory.integrations.vibe_blog import reference_prompts, resolve_prompt
from tests.atif_fixtures import lines, save
from tests.test_atif_live_projection import event, reply


ARTICLE = "## Draft\r\n" + ("Keep quotes, tabs\t and trailing spaces.  \r\n" * 12) + "\r\n"
PROMPTS = [f"{task}\r\n\r\n{ARTICLE}Focus on {i}." for i, task in enumerate(("Tone", "Logic"))]
TARGET = {"runtime": {"adapter": {"type": "langgraph"}, "atif": {"source": "langfuse"}}}


def test_only_user_role_model_deltas_share_blocks():
    tool = {"role": "tool", "tool_call_id": "c", "content": ARTICLE}
    first = {"role": "user", "message_index": 0, "content": PROMPTS[0]}
    second = {"role": "user", "message_index": 2, "content": PROMPTS[1]}
    orphan = {"owner": "unknown", "model_input_delta": [second]}
    doc = {"steps": [{"source": "user", "message": ARTICLE},
                     {"source": "agent", "message": ARTICLE, "observation": {"results": [{"content": ARTICLE}]},
                      "extra": {"abb": {"model_input_delta": [first, tool]}}}],
           "extra": {"abb": {"unassigned_model_calls": [orphan]}}}
    before = deepcopy(doc)
    reference_prompts(doc)
    assert doc["extra"]["abb"]["prompt_blocks"] == {"P1": ARTICLE}
    for entry, expected in zip([first, second], PROMPTS):
        assert {"prompt_ref": "P1"} in entry["content_parts"]
        entry["content"] = resolve_prompt(doc, entry)
        del entry["content_parts"]
    del doc["extra"]["abb"]["prompt_blocks"]
    assert doc == before


def test_different_or_short_passages_stay_literal():
    texts = [PROMPTS[0], PROMPTS[1].replace("Keep", "keep", 1), "A\n\nShort", "B\n\nShort"]
    doc = {"steps": [], "extra": {"abb": {"pending_requests": [
        {"model_input_delta": [{"role": "user", "content": text}]} for text in texts]}}}
    before = deepcopy(doc)
    reference_prompts(doc)
    assert doc == before


def test_vibe_blog_live_pending_and_frozen_capture_match(tmp_path):
    run = {"run_id": "run", "agent_id": "vibe-blog", "status": "succeeded"}
    save(tmp_path / "run.json", run)
    save(tmp_path / "request/target.json", TARGET)
    save(tmp_path / "steps/0001/input.json", {"payload": "write", "input_id": "0001"})
    save(tmp_path / "steps/0001/result.json", {"status": "succeeded", "output": "done"})
    trace = TraceBuffer("run", "vibe-blog", target=TARGET, require_client=True)
    trace.turn(1, "write")
    wire = []
    for i, prompt in enumerate(PROMPTS):
        cid = f"c{i}"
        request = event("llm_request", cid, payload={"messages": [{"role": "user", "content": prompt}]})
        wire.append(request)
        trace.event(request)
        pending = generate_trajectory(trace)
        delta, = pending["extra"]["abb"]["pending_requests"][0]["model_input_delta"]
        assert resolve_prompt(pending, delta) == prompt
        if i:
            assert "content_parts" in delta
            assert "prompt_blocks" not in first["extra"]["abb"]
        response = reply("done")
        wire.append(event("llm_response", cid, payload=response))
        trace.event(wire[-1])
        client = event("client_response", cid, complete=True, client_payload=response)
        path = f"logs/client_responses/{cid}.json"
        trace.event(client, file=path)
        save(tmp_path / path, client["data"])
        if i == 0:
            first = generate_trajectory(trace)
            assert "prompt_blocks" not in first["extra"]["abb"]
    lines(tmp_path / "logs/network.jsonl", wire)
    live = generate_trajectory(trace)
    saved = generate_trajectory(tmp_path)

    def deltas(doc):
        return [step["extra"]["abb"]["model_input_delta"][0] for step in doc["steps"]
                if step.get("llm_call_count")]

    assert live["extra"]["abb"]["prompt_blocks"] == saved["extra"]["abb"]["prompt_blocks"] == {"P1": ARTICLE}
    assert deltas(live) == deltas(saved)
    assert [resolve_prompt(live, entry) for entry in deltas(live)] == PROMPTS
    assert generate_trajectory(trace) == live
    previous = generate_trajectory(read_evidence(tmp_path, builder_version=36, include_network=False))
    save(tmp_path / "run.json", {**run, "agent_id": "other"})
    for doc in [previous, generate_trajectory(tmp_path)]:
        assert "prompt_blocks" not in doc["extra"]["abb"]
        assert [entry["content"] for entry in deltas(doc)] == PROMPTS
