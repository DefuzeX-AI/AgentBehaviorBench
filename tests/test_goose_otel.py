"""Official Goose releases and network evidence for context operations."""
import json
import shutil

import pytest

from agentbench.evaluation.targets import prepare_target
from agentbench.observe.catalog import enabled_agents, resolve_agent, select_agent
from agentbench.runtime.agentcontainer.config import AgentContainerConfig, tomllib
from agentbench.runtime.source import prepare_agent_source
from agentbench.trajectory.atif.export import build_export
from agentbench.trajectory.atif.reader import read_evidence
from agentbench.trajectory.atif.slim import check_pointers, stored_document
from tests.atif_fixtures import event, lines, response
from tests.registered_agents import unit
from tests.test_atif_native_acp import NS, exchange, fixture, native


def test_goose_install_uses_official_release_for_both_architectures(tmp_path):
    root = unit("goose")
    registry = root.parents[1] / "registry.toml"
    registration = resolve_agent(select_agent(enabled_agents(registry), "goose"), registry)
    rev = tomllib.loads((root / "agent.toml").read_text())["source"]["revision"]
    clean = tmp_path / "clean"
    shutil.copytree(root, clean, ignore=shutil.ignore_patterns("agent", "ground_truth", "issues", "__pycache__"))
    prepare_agent_source(clean)
    historical = prepare_target(registration, rev, cache_dir=tmp_path / "targets")
    historical.validate()
    for path in (clean, historical.registration.path):
        cfg = AgentContainerConfig.from_agent_dir(path, secret_resolver=None, environ={}, resolve_model=False)
        assert cfg.otel.profile == "native-otlp"
        build = cfg.dockerfile.read_text()
        assert "sha256sum -c" in build and "git apply" not in build and "cargo build" not in build
        assert not list((path / "install").glob("*.patch"))
        for name, arch in (("distribution.json", "x86_64"), ("distribution-arm64.json", "aarch64")):
            release = json.loads((path / "agent" / name).read_text())
            assert release["commit"] == rev
            assert release["platform"] == arch + "-unknown-linux-gnu"
            assert release["url"] == (f"https://github.com/aaif-goose/goose/releases/download/{release['tag']}/"
                                      f"goose-{release['platform']}.tar.bz2")
            assert len(bytes.fromhex(release["sha256"])) == 32
            assert f"agent/{name}" in build


def test_goose_summary_is_one_model_call_not_a_second_tool(tmp_path):
    prompt = [{"role": "system", "content": "Your task is to summarize a tool call & response pair to save tokens."},
              {"role": "user", "content": "tool result"}]
    span = native("goose", "summarize_tool_call", 1, {
        "gen_ai.operation.name": "chat", "gen_ai.request.model": "m",
        "goose.summary.tool_call_id": "call_1",
        "gen_ai.input.messages": [{"role": "user", "parts": [{"type": "text", "content": "tool result"}]}],
        "gen_ai.output.messages": [{"role": "assistant", "parts": [{"type": "text", "content": "summary"}]}],
    })
    fixture(tmp_path, "goose", [span], exchange("s", prompt, response("summary")))
    evidence = read_evidence(tmp_path)
    model, = evidence.models
    assert model["agent_otel"] and "reply_evidence" not in model
    assert not evidence.tools


def summary_request(text="tool result"):
    return [{"role": "system", "content": "Your task is to summarize a tool call & response pair to save tokens."},
            {"role": "user", "content": text}]


def compact_request():
    return [{"role": "system", "content": "## Task Context\n- An llm context limit was reached when a user "
             "was in a working session with an agent (you)\n**Conversation History:**\nexample"},
            {"role": "user", "content": "Please summarize the conversation history provided in the system prompt."}]


@pytest.mark.parametrize("case", ["ok", "reordered", "subset", "duplicate", "truncated", "legacy", "other"])
def test_network_summary_batch_without_otel(tmp_path, case):
    calls = exchange("a", summary_request(), response("first")) + exchange("b", summary_request(), response("second"))
    if case == "truncated":
        calls[1]["data"]["truncated"] = True
    if case == "duplicate":
        calls += exchange("m", [], response("hello"))
        calls += exchange("c", summary_request(), response("first")) + exchange("d", summary_request(), response("second"))
    suffix = {"reordered": "second\nfirst", "subset": "first"}.get(case, "first\nsecond")
    messages = [{"role": "user", "content": "prompt</turn-context>\n" + suffix}]
    calls += exchange("end", messages, response("done"))
    fixture(tmp_path, "other" if case == "other" else "goose", [], calls)
    bundle = read_evidence(tmp_path, builder_version=24 if case == "legacy" else 25)
    assert len(bundle.models) == len(calls) // 2 and not bundle.tools
    assert all(m["sources"] == ["network"] and not m.get("agent_otel") for m in bundle.models)
    assert any(i.code == "agent_otel_models_missing" for i in bundle.issues)
    if case in ("other", "legacy"):
        assert not any("context_operation" in m for m in bundle.models)
    else:
        assert bundle.models[0]["context_operation"] == "tool_summary"
    refs = [m["reply_evidence"] for m in bundle.models if m.get("reply_evidence")]
    assert [e["batch_index"] for e in refs] == ([0, 1] if case == "ok" else [])
    assert all(e["pointer"] == {"file": "network.jsonl", "line": 5} for e in refs)


@pytest.mark.parametrize("manual", [True, False])
def test_goose_compaction_preserves_wire_output_and_actual_clock(tmp_path, manual):
    msg = "Your context was compacted" + (" at the user's request" if manual else "")
    messages = [{"role": "system", "content": "regular"},
                {"role": "user", "content": "# Conversation Summary\n\n## Current Work\nexample"},
                {"role": "assistant", "content": msg + ". The previous message contains a summary of the conversation so far."}]
    raw = '{"current_work":"example"}'
    calls = exchange("c", compact_request(), response(raw)) + exchange("m", messages, response("done"))
    fixture(tmp_path, "goose", [], calls)
    result, bundle = build_export(tmp_path)
    model, = [m for m in bundle.models if m["call_id"] == "c"]
    assert model["clock"]["unix_nano"] == NS
    doc = stored_document(result.document, tmp_path)
    check_pointers(doc, tmp_path)
    step, = [s for s in doc["steps"] if s.get("extra", {}).get("abb", {}).get("context_operation")]
    abb = step["extra"]["abb"]
    assert step["message"] == raw and step["llm_call_count"] == 1
    assert abb["context_operation"] == "context_compaction" and abb["sources"] == ["network"]
    assert abb["context_update"] == {"pointer": {"file": "network.jsonl", "line": 3}, "message_index": 1}
    assert "reply_evidence" not in abb


def test_goose_main_span_not_paired_to_same_text_summary(tmp_path):
    span = native("goose", "stream_response_from_provider", 1, {
        "gen_ai.operation.name": "chat",
        "gen_ai.output.messages": [{"role": "assistant", "parts": [{"type": "text", "content": "OK"}]}]})
    calls = exchange("s", summary_request(), response("OK")) + exchange("m", [], response("OK"))
    fixture(tmp_path, "goose", [span], calls)
    records = {m["call_id"]: m for m in read_evidence(tmp_path).models}
    assert records["s"]["sources"] == ["network"]
    assert records["m"]["sources"] == ["network", "trace"]


def test_goose_does_not_infer_compaction_from_user_text(tmp_path):
    prompt = compact_request()
    prompt[0]["content"] = "unrelated system prompt"
    calls = exchange("user", prompt, response("unrelated"))
    fixture(tmp_path, "goose", [], calls)
    assert "context_operation" not in read_evidence(tmp_path).models[0]


def test_cancelled_compaction_retains_frames_and_error_without_an_acp_delivery(tmp_path):
    calls = exchange("c", compact_request(), response("unused"))[:1]
    calls.extend([event("llm_delta", call_id="c", sequence=1, payload={
        "choices": [{"index": 0, "delta": {"content": "summary"}, "finish_reason": "stop"}]}),
        event("llm_error", call_id="c", error_code="reset", error="stream reset by client (CANCEL)")])
    fixture(tmp_path, "goose", [], calls)
    lines(tmp_path / "steps/0001/acp-events.jsonl", [
        event("session_update", session_id="s", update={
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "summary"}})])
    bundle = read_evidence(tmp_path)
    assert any(e["event"] == "session_update" for e in bundle.native_events)
    model, = bundle.models
    assert model["output"]["text"] == "summary"
    assert model["sources"] == ["network"] and "context_update" not in model
    assert model["terminal_failure"]["status"] == "cancelled"
    assert [e["line"] for e in model["evidence"]] == [1, 2, 3]


@pytest.mark.parametrize("case", ["truncated", "unmarked", "reordered", "legacy"])
def test_no_unconfirmed_compaction_reference(tmp_path, case):
    messages = [{"role": "system", "content": "regular"},
                {"role": "user", "content": "summary"},
                {"role": "assistant", "content": "Your context was compacted. The previous message contains a summary of the conversation so far."}]
    if case == "unmarked":
        messages[2]["content"] = "unrelated"
    later = exchange("m", messages, response("ok"))
    if case == "truncated":
        later[0]["data"]["truncated"] = True
    compact = exchange("c", compact_request(), response("summary"))
    fixture(tmp_path, "goose", [], later + compact if case == "reordered" else compact + later)
    data = read_evidence(tmp_path, builder_version=24 if case == "legacy" else 25)
    assert not any(m.get("context_update") for m in data.models)
