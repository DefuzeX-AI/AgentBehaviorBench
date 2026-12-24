"""The registered Gemini CLI must export native message spans into its Case receiver."""
from pathlib import Path
from agentbench.harness.otel.config import read_config
from agentbench.harness.otel import create_session
from agentbench.adapter.acp.config import ACPConfig
from agentbench.adapter.acp.process import child_environment

ROOT = Path(__file__).resolve().parents[1] / 'resources/agents/71-gemini-cli'

def test_gemini_native_exporter_receives_case_endpoint_and_content_switches(tmp_path):
    config = read_config(ROOT)
    assert config.profile == 'native-otlp'
    assert config.protocol == 'http/json'
    capture = create_session(config, tmp_path, 'gemini-cli')
    try:
        env = child_environment(ACPConfig.from_agent_dir(ROOT), target=capture.environment)
        assert env['GEMINI_TELEMETRY_ENABLED'] == 'true'
        assert env['GEMINI_TELEMETRY_TRACES_ENABLED'] == 'true'
        assert env['GEMINI_TELEMETRY_LOG_PROMPTS'] == 'true'
        assert env['GEMINI_TELEMETRY_TARGET'] == 'local'
        assert env['GEMINI_TELEMETRY_OTLP_PROTOCOL'] == 'http'
        assert env['GEMINI_TELEMETRY_OTLP_ENDPOINT'] == capture.receiver.endpoint
        assert env['OTEL_EXPORTER_OTLP_TRACES_ENDPOINT'] == capture.receiver.endpoint + '/v1/traces'
    finally:
        capture.close()
