"""Whale requires a native client model independently of the selected target."""
import json
from types import SimpleNamespace

import pytest

from agentbench.evaluation.model_configuration import agent_model_configuration
from agentbench.runtime.agentcontainer.config import AgentContainerConfig
from agentbench.runtime.contracts import EnvironmentSecretResolver, MissingSecretError
from agentbench.runtime.interception import policy
from agentbench.runtime.interception.config import InterceptionConfig, InterceptionConfigurationError
from agentbench.runtime.interception.native_model import bind_model_routes, model_declaration
from agentbench.runtime.interception.service_config import prepare_service_config
from tests.test_issue478 import launcher, UNIT


def runtime(env):
    return AgentContainerConfig.from_agent_dir(
        UNIT, environ=env, secret_resolver=EnvironmentSecretResolver(env))


@pytest.mark.parametrize("provider, key, model", [
    ("openrouter", "OPENROUTER_API_KEY", "deepseek/deepseek-v4.1-flash-1017"),
    ("defuze_server", "KUMA_API_KEY", "deepseek-flash"),
])
def test_whale_uses_selected_target_without_deepseek_key(tmp_path, monkeypatch, provider, key, model):
    monkeypatch.setattr(policy, "ACP_MODEL_MODE", "replace")
    env = {"ABB_MODEL_PROVIDER": provider, "ABB_MODEL": model, key: "synthetic-target-key",
           "DEEPSEEK_BASE_URL": "https://client.example/v1"}
    cfg = runtime(env)
    config = bind_model_routes(InterceptionConfig.from_agent_dir(UNIT), cfg.model_target)
    data, tokens = prepare_service_config(
        config, agent_id="whale", max_trace_bytes=4096, secret_dir=tmp_path,
        secret_resolver=EnvironmentSecretResolver(env), environ=env,
        model_provider=cfg.replacement_model_provider)
    native = launcher().environment({**cfg.environment, **tokens})
    assert native["WHALE_MODEL"] == "deepseek-v4-pro"
    assert native["WHALE_API"] == "chat_completions"
    assert native["DEEPSEEK_BASE_URL"] == "https://client.example/v1"
    assert config.routes[0].matches(host="client.example", port=443,
                                    method="POST", path="/v1/chat/completions")
    assert native["DEEPSEEK_API_KEY"] == (tmp_path / "shared.token").read_text()
    assert (tmp_path / "target.secret").read_text() == env[key]
    assert data["target"]["provider_id"] == provider
    assert data["target"]["model"] == model
    public = agent_model_configuration([SimpleNamespace(path=UNIT, agent_id="whale")],
                                       environ=env, model=None)["whale"]
    assert public["target"]["model"] == model
    assert public["target"]["client"]["model"] == native["WHALE_MODEL"]
    assert env[key] not in json.dumps([native, data, public])


def test_whale_does_not_fall_back_to_source_key(monkeypatch):
    monkeypatch.setattr(policy, "ACP_MODEL_MODE", "replace")
    with pytest.raises(MissingSecretError, match="OPENROUTER_API_KEY"):
        runtime({"ABB_MODEL_PROVIDER": "openrouter", "ABB_AGENT_RUN_MODEL": "test-model",
                 "DEEPSEEK_API_KEY": "wrong-key"})


def test_observe_requires_exact_native_selection(monkeypatch):
    monkeypatch.setattr(policy, "ACP_MODEL_MODE", "observe")
    with pytest.raises(InterceptionConfigurationError, match="exact"):
        runtime({"ABB_MODEL_PROVIDER": "openrouter", "ABB_AGENT_RUN_MODEL": "test-model",
                 "OPENROUTER_API_KEY": "synthetic-key"})
    cfg = runtime({"ABB_MODEL_PROVIDER": "deepseek", "DEEPSEEK_MODEL": "deepseek-v4-pro",
                   "DEEPSEEK_API_KEY": "native-test-key"})
    assert launcher().environment(cfg.environment)["DEEPSEEK_API_KEY"] == "native-test-key"


@pytest.mark.parametrize("extra", [
    {"provider": "deepseek"}, {"metadata_paths": ["/models"]}, {"source": "replace"},
    {"client": {}}, {"client": {"provider": "x", "model": "bad name"}},
])
def test_invalid_client_declaration(extra):
    model = {"client": {"provider": "deepseek", "model": "native"}, **extra}
    with pytest.raises(InterceptionConfigurationError, match="model.client"):
        model_declaration({"framework": "acp", "model": model, "llm_interception": {}})
