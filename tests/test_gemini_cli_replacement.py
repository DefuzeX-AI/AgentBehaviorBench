from pathlib import Path
from types import SimpleNamespace
from agentbench.runtime.interception.config import InterceptionConfig
from agentbench.runtime.agentcontainer.config import AgentContainerConfig
from agentbench.runtime.contracts import EnvironmentSecretResolver
from agentbench.runtime.interception.service_config import prepare_service_config
from agentbench.evaluation.model_configuration import agent_model_configuration

ROOT = Path(__file__).resolve().parents[1] / 'resources/agents/71-gemini-cli'

def test_gemini_replacement_handoff_without_google_key(tmp_path):
    env = {'ABB_MODEL_PROVIDER': 'deepseek', 'DEEPSEEK_MODEL': 'replacement-model',
           'DEEPSEEK_API_KEY': 'test-target-secret', 'DEEPSEEK_BASE_URL': 'https://target.example/v1'}
    resolver = EnvironmentSecretResolver(env)
    interception = InterceptionConfig.from_agent_dir(ROOT)
    assert interception.mode == 'replace'
    runtime = AgentContainerConfig.from_agent_dir(ROOT, environ=env, secret_resolver=resolver)
    assert runtime.model_target is None  # Preserve Gemini wire protocol, not a shared OpenAI launcher.
    assert 'GEMINI_API_KEY' not in runtime.environment
    data, tokens = prepare_service_config(interception, agent_id='gemini-cli', max_trace_bytes=4096,
        secret_dir=tmp_path, secret_resolver=resolver, environ=env,
        model_provider=runtime.replacement_model_provider)
    assert data['target']['model'] == 'replacement-model'
    assert tokens['GEMINI_API_KEY'] != env['DEEPSEEK_API_KEY']
    assert (tmp_path / 'gemini.token').read_text() == tokens['GEMINI_API_KEY']
    assert (tmp_path / 'target.secret').read_text() == env['DEEPSEEK_API_KEY']
    saved = agent_model_configuration([SimpleNamespace(path=ROOT, agent_id='gemini-cli')], environ=env, model=None)
    assert saved['gemini-cli']['mode'] == 'replace'
    assert saved['gemini-cli']['routing']['targets']['default']['model'] == 'replacement-model'


def test_explicit_wire_replacement_ignores_shared_observe_switch(tmp_path, monkeypatch):
    from agentbench.runtime.interception import policy
    monkeypatch.setattr(policy, 'ACP_MODEL_MODE', 'observe')
    test_gemini_replacement_handoff_without_google_key(tmp_path)


def test_gemini_uses_default_defuze_target_without_google_key(tmp_path):
    env = {'KUMA_API_KEY': 'test-kuma-secret', 'DEFUZE_MODEL': 'deepseek-chat'}
    resolver = EnvironmentSecretResolver(env)
    config = InterceptionConfig.from_agent_dir(ROOT)
    runtime = AgentContainerConfig.from_agent_dir(ROOT, environ=env, secret_resolver=resolver)
    data, tokens = prepare_service_config(config, agent_id='gemini-cli', max_trace_bytes=4096,
        secret_dir=tmp_path, secret_resolver=resolver, environ=env,
        model_provider=runtime.replacement_model_provider)
    assert data['target']['target_plugin'] == 'defuze_server'
    assert tokens['GEMINI_API_KEY'] != env['KUMA_API_KEY']
