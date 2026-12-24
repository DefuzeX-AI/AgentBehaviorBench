"""ZeroClaw source preparation, scoped OTLP configuration and native event pairing."""
import json
import shutil

import pytest

from agentbench.evaluation.targets import prepare_target
from agentbench.harness.otel.profiles.native import environment
from agentbench.observe.catalog import enabled_agents, resolve_agent, select_agent
from agentbench.runtime.agentcontainer.config import AgentContainerConfig, tomllib
from agentbench.runtime.source import prepare_agent_source
from agentbench.trajectory.atif.reader import read_evidence
from tests.atif_fixtures import call, event, response
from tests.registered_agents import unit
from tests.test_acp_shared_provider import launcher
from tests.test_atif_native_acp import NS, exchange, fixture, native


def test_build_from_clean_and_historical_install(tmp_path):
    original = unit("zeroclaw")
    registry = original.parents[1] / "registry.toml"
    registration = resolve_agent(select_agent(enabled_agents(registry), "zeroclaw"), registry)
    clean = tmp_path / "clean"
    shutil.copytree(original, clean, ignore=shutil.ignore_patterns("agent", "ground_truth", "issues", "__pycache__"))
    prepare_agent_source(clean)
    manifest = tomllib.loads((clean / "agent.toml").read_text())
    rev = manifest["source"]["revision"]
    historical = prepare_target(registration, rev, cache_dir=tmp_path / "targets")
    for root in (clean, historical.registration.path):
        cfg = AgentContainerConfig.from_agent_dir(root, secret_resolver=None, environ={}, resolve_model=False)
        assert cfg.otel.profile == "native-otlp"
        assert manifest["atif"]["source"] == "acp_otel"
        source = json.loads((root / "agent/distribution.json").read_text())
        assert source["commit"] == rev
        assert source["url"].endswith("/zip/" + rev)
        dockerfile = cfg.dockerfile.read_text()
        assert "observability-otel" in dockerfile and "cargo build --locked" in dockerfile
        assert "releases/download" not in dockerfile
        assert "FROM scratch AS windows" in dockerfile
        assert "--target x86_64-pc-windows-gnu" in dockerfile
        assert dockerfile.count('--features "$ZEROCLAW_FEATURES"') == 2


@pytest.mark.parametrize("capture", [True, False])
def test_receiver_is_local_and_obeys_capture_policy(monkeypatch, capture):
    from agentbench.harness.otel.config import CaptureConfig

    config = launcher("zeroclaw").config_toml
    endpoint = "http://127.0.0.1:4318"
    for k, v in environment(CaptureConfig(profile="native-otlp", capture_content=capture), endpoint, "zeroclaw").items():
        monkeypatch.setenv(k, v)
    settings = tomllib.loads(config("https://example.test", "m"))["observability"]
    assert settings["backend"] == "otel" and settings["otel_endpoint"] == endpoint
    assert settings["otel_genai_content"] == settings["otel_tool_io"] == ("full" if capture else "off")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://example.test:4318")
    with pytest.raises(ValueError, match="loopback"):
        config("https://example.test", "m")


def llm(name, ordinal, **extra):
    attrs = {"gen_ai.operation.name": name, "gen_ai.request.model": "m", "zeroclaw.turn_id": "one", **extra}
    row = native("zeroclaw", name, ordinal, attrs, parent=1)
    # These events bracket the request on the wire. Neither spans the entire exchange.
    start = NS + (10000 if name == "llm.response" else -10000)
    row["span"].update(startTimeUnixNano=str(start), endTimeUnixNano=str(start + 100))
    return row


@pytest.mark.parametrize("case", ["ok", "newlines", "args", "ambiguous", "overlap", "wrong_turn", "old",
                                  "other", "missing", "wrong_model", "auto", "truncated", "text"])
def test_native_request_response_pairs(tmp_path, case):
    message = {"role": "assistant", "tool_calls": [
        {"id": "tool-1", "name": "calculate_sum", "arguments": {"a": 19, "b": 23}}]}
    spans = [native("zeroclaw", "gen_ai.agent.invoke", 1, {}), llm("llm.request", 2)]
    if case == "overlap":
        spans.append(llm("llm.request", 4))
    attrs = {} if case == "missing" else {"gen_ai.output.messages": [message]}
    if case == "wrong_turn":
        attrs["zeroclaw.turn_id"] = "other"
    spans.append(llm("llm.response", 3, **attrs))
    if case == "auto":
        spans[-1]["origin"] = "auto_instrumented"
    text = {"newlines": "\n\n", "text": "different"}.get(case, "")
    payload = response(text, [call(args='{"a":0}') if case == "args" else call()])
    wire = exchange("a", [], payload)
    if case == "ambiguous":
        wire.extend(exchange("b", [], payload))
    if case == "truncated":
        wire[1]["data"]["truncated"] = True
    if case == "wrong_model":
        wire[0]["data"]["payload"]["model"] = "other"
    fixture(tmp_path, "other" if case == "other" else "zeroclaw", spans, wire)
    models = read_evidence(tmp_path, builder_version=21 if case == "old" else 22).models
    linked = [m for m in models if m.get("call_id") and m.get("agent_otel")]
    assert len(linked) == int(case in ("ok", "newlines"))
    if linked:
        assert len(models) == 1 and linked[0]["output"]["text"] == text


def test_start_and_result_yield_one_execution(tmp_path):
    attrs = {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.call.id": "a", "tool.name": "read",
             "input.value": {"file": "file.txt"}}
    spans = [native("zeroclaw", "tool_call.start", 1, attrs),
             native("zeroclaw", "tool_call.result", 2, {**attrs, "output.value": "done"})]
    fixture(tmp_path, "zeroclaw", spans, [])
    tool, = read_evidence(tmp_path).tools
    assert tool["outputs"] == "done" and tool["agent_otel"][0]["line"] == 2


@pytest.mark.parametrize("finished", [True, False])
def test_stream_disconnect_preserves_failure(tmp_path, finished):
    msg = {"role": "assistant", "content": "done"}
    rows = [llm("llm.request", 1), llm("llm.response", 2, **{"gen_ai.output.messages": [msg]})]
    chunk = {"choices": [{"delta": {"content": "done"}, "finish_reason": "stop" if finished else None}]}
    events = [event("llm_request", call_id="a", payload={"model": "m", "messages": []}),
              event("llm_delta", call_id="a", sequence=1, payload=chunk),
              event("llm_error", call_id="a", error_code="transport_error", error="Client disconnected.")]
    fixture(tmp_path, "zeroclaw", rows, events)
    models = read_evidence(tmp_path).models
    wire, = [m for m in models if m.get("call_id")]
    assert bool(wire.get("agent_otel")) == finished
    assert wire["status"] == "error" and wire["terminal_failure"]["code"] == "transport_error"
