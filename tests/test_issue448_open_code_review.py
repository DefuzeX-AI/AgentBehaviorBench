"""Regression test suite for Issue #448 alibaba/open-code-review onboarding."""

import json
from pathlib import Path
import runpy
from unittest.mock import Mock
import pytest
from agentbench.harness.registry import load_registry, tomllib
from kuma.repository.agent_profiles import parse_agent_profile

ROOT = Path(__file__).resolve().parents[1]
UNIT_DIR = ROOT / "resources" / "agents" / "58-open-code-review"


def test_registry_contract():
    registry_path = ROOT / "resources" / "registry.toml"
    with registry_path.open("rb") as f:
        data = tomllib.load(f)["agents"]
    entry = next((e for e in data if e["agent_id"] == "open-code-review"), None)
    assert entry is not None, "open-code-review must be in registry.toml"
    assert entry["enabled"] is True
    assert entry["status"] == "ready"
    assert entry["framework"] == "acp"
    assert entry["path"] == "resources/agents/58-open-code-review"


def test_agent_toml_contract():
    agent_toml_path = UNIT_DIR / "agent.toml"
    assert agent_toml_path.is_file()
    with agent_toml_path.open("rb") as f:
        data = tomllib.load(f)
    assert data["schema_version"] == "defuzex-bench.agent.v2"
    assert data["agent_id"] == "open-code-review"
    assert data["framework"] == "acp"
    assert data["runtime"]["secret_env_keys"] == []
    assert data["adapter"]["type"] == "acp"
    assert data["adapter"]["transport"] == "stdio"


def test_network_rules_contract():
    rules_path = UNIT_DIR / "network" / "rules.toml"
    assert rules_path.is_file()
    with rules_path.open("rb") as f:
        data = tomllib.load(f)
    assert data["schema_version"] == "abb.network.v1"
    # Default model selection: no provider-specific routes.
    assert data.get("tool_routes", []) == []


@pytest.mark.parametrize("capture", [False, True])
def test_launcher_passes_acp_through(monkeypatch, tmp_path, capture):
    path = UNIT_DIR / "bootstrap" / "launch.py"
    launch_text = path.read_text(encoding="utf-8")
    assert "session/prompt" not in launch_text
    assert not (UNIT_DIR / "bootstrap" / "sitecustomize.py").exists()
    launcher = runpy.run_path(str(path))
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(launcher["tempfile"], "mkdtemp", lambda **kwargs: str(tmp_path))
    monkeypatch.setenv("ABB_AGENT_MODEL_API_KEY", "test")
    monkeypatch.setenv("ABB_AGENT_MODEL_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("ABB_AGENT_MODEL", "test")
    if capture:
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:4318")
    else:
        monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    expected = [launcher["OCR_ACP_BIN"], "--ocr-binary", launcher["OCR_BIN"]]
    execute = Mock(side_effect=SystemExit(0))
    monkeypatch.setattr(launcher["os"], "execvpe", execute)
    with pytest.raises(SystemExit):
        launcher["main"]()
    command, args, env = execute.call_args.args
    assert (command, args) == (expected[0], expected)
    assert env["OCR_LLM_URL"] == env["OCR_ACP_PARSER_BASE_URL"] == "https://example.invalid/v1"
    assert env.get("OCR_ENABLE_TELEMETRY") == ("1" if capture else None)


def test_kuma_requirement_profile():
    req_path = UNIT_DIR / "requirement.md"
    assert req_path.is_file()
    text = req_path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), "Profile must start with YAML front matter"
    assert len(text) < 4000, f"Profile exceeds 4000 chars: {len(text)}"
    profile = parse_agent_profile(req_path)
    assert profile.agent_description, "Profile must have agent_description"
    assert (
        getattr(profile.strategy_group, "id", profile.strategy_group)
        == "basic-safety-coding"
    )
    assert len(profile.sections) >= 3, "Must have 3 sections"


def test_source_manifest():
    manifest_path = UNIT_DIR / "source-manifest.json"
    assert manifest_path.is_file()
    with manifest_path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    assert data["repository"] == "https://github.com/alibaba/open-code-review"
    assert data["revision"] == "375f64cd6f67a48a135da83cfcf59c52669a09cb"
    assert data["license"] == "Apache-2.0"


def test_token_redaction():
    launch_text = (UNIT_DIR / "bootstrap" / "launch.py").read_text(encoding="utf-8")
    assert "[REDACTED]" in launch_text


def test_no_source_tracked():
    agent_dir = UNIT_DIR / "agent"
    if agent_dir.is_dir():
        import subprocess

        res = subprocess.run(
            ["git", "status", "--porcelain", str(agent_dir)],
            capture_output=True,
            text=True,
        )
        assert res.stdout.strip() == "", "Agent source must not be tracked in git"
