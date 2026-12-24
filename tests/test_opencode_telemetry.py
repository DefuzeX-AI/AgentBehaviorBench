"""The native AI SDK must respect the runner's content capture policy."""
import runpy

from tests.registered_agents import unit


def test_opencode_model_spans_require_exporter_and_content_opt_in():
    prepare = runpy.run_path(str(unit("opencode") / "bootstrap/launch.py"))["prepare"]
    env = {
        "ABB_AGENT_MODEL_API_KEY": "fixture",
        "ABB_AGENT_MODEL_BASE_URL": "https://example.invalid/v1",
        "ABB_AGENT_MODEL": "test",
        "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "true",
    }
    command, _, settings = prepare(env)
    assert "experimental" not in settings
    env["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"] = "http://127.0.0.1:4318/v1/traces"
    enabled_command, child, enabled = prepare(env)
    assert enabled_command == command
    assert "OPENCODE_PURE" not in child
    assert child["OPENCODE_DISABLE_PROJECT_CONFIG"] == "1"
    observer = (unit("opencode") / "bootstrap/observe.mjs").resolve()
    assert observer.is_file()
    assert enabled == {**settings, "experimental": {"openTelemetry": True}, "plugin": [observer.as_uri()]}
    env["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = "false"
    assert prepare(env)[2] == settings


def test_effect_root_and_sdk_children_have_separate_origins(tmp_path):
    import json
    from agentbench.harness.otel.config import CaptureConfig
    from agentbench.harness.otel.evidence import EvidenceWriter

    sink = EvidenceWriter(tmp_path, CaptureConfig("native-otlp"))
    parent = {"name": "Server.listen", "traceId": "12" * 16, "spanId": "34" * 8}
    child = {"name": "SessionHttpApi.prompt", "traceId": parent["traceId"],
             "spanId": "56" * 8, "parentSpanId": parent["spanId"]}
    sink.accept_json({"resourceSpans": [{"scopeSpans": [
        {"scope": {"name": "abb.instrumentation.opencode.effect"}, "spans": [parent]},
        {"scope": {"name": "opencode"}, "spans": [child]},
    ]}]}, transport="http")
    rows = [json.loads(line) for line in (tmp_path / "spans.jsonl").read_text().splitlines()]
    assert [r["origin"] for r in rows] == ["auto_instrumented", "agent_native"]
    assert [r["span"] for r in rows] == [parent, child]
