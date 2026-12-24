"""Provider selection follows deployment data and preserves credential isolation."""
from itertools import product
from types import MappingProxyType

import pytest

from agentbench.runtime.contracts.secrets import EnvironmentSecretResolver, MissingSecretError
from agentbench.runtime.interception.config import CredentialConfig, InterceptionConfig, InterceptionConfigurationError
from agentbench.runtime.interception.provider_catalog import DEFAULT_PROVIDER_CATALOG
from agentbench.runtime.interception.providers import resolve_model_provider
from agentbench.runtime.interception.service_config import prepare_service_config


@pytest.fixture(autouse=True)
def legacy_priority_catalog(tmp_path, monkeypatch):
    """Exercise deployment-configured priority selection without a fixed default.

    The bundled Defuze default is covered in test_defuze_server.py.
    """
    import agentbench.runtime.interception.provider_catalog as catalog
    path = tmp_path / 'legacy-providers.toml'
    path.write_text(DEFAULT_PROVIDER_CATALOG.read_text().replace('default = "defuze_server"\n', ''))
    monkeypatch.setattr(catalog, 'DEFAULT_PROVIDER_CATALOG', path)


@pytest.mark.parametrize('present', list(product((False, True), repeat=3)))
def test_credential_priority(present):
    names = ('openrouter', 'deepseek', 'glm')
    env = {f'{name.upper()}_API_KEY': 'test-secret' if exists else ' \t'
           for name, exists in zip(names, present)}
    provider = resolve_model_provider(model='chosen-model', environ=env)
    target = provider.resolve(env)
    expected = next((name for name, exists in zip(names, present) if exists), 'openrouter')
    assert target.provider_id == expected
    assert target.credential_env == f'{expected.upper()}_API_KEY'


@pytest.mark.parametrize('name,key,model_var,url_var,url', [
    ('deepseek', 'DEEPSEEK_API_KEY', 'DEEPSEEK_MODEL', 'DEEPSEEK_BASE_URL', 'https://api.deepseek.com'),
    ('glm', 'GLM_API_KEY', 'GLM_MODEL', 'GLM_API_BASE_URL', 'https://open.bigmodel.cn/api/paas/v4'),
])
def test_direct_provider_config_and_service_credentials(tmp_path, name, key, model_var, url_var, url):
    env = {key: 'upstream-test-secret', model_var: 'configured-model'}
    provider = resolve_model_provider(environ=env)
    target = provider.resolve(env)
    assert (target.provider_id, target.model, target.base_url) == (name, 'configured-model', url)
    assert target.target_plugin == 'compatible-json'
    config = InterceptionConfig('pem-env', MappingProxyType({}),
        (CredentialConfig('native', 'OPENAI_API_KEY', 'bearer-token'),), ())
    data, agent_env = prepare_service_config(config, agent_id='fixture', max_trace_bytes=4096,
        secret_dir=tmp_path, secret_resolver=EnvironmentSecretResolver(env), environ=env)
    assert (tmp_path / 'target.secret').read_text() == env[key]
    assert data['target']['provider_id'] == name
    assert data['target']['endpoint_paths']['/chat/completions'] == '/chat/completions'
    assert 'upstream-test-secret' not in repr(data)
    assert agent_env['OPENAI_API_KEY'] != env[key]
    override = {**env, url_var: 'https://deployment.example/custom/'}
    assert resolve_model_provider(model='cli-model', environ=override).resolve(override).model == 'cli-model'
    assert provider.resolve(override).base_url == 'https://deployment.example/custom'


def test_explicit_selection_wins_and_does_not_fall_back_on_missing_key():
    env = {'OPENROUTER_API_KEY': 'present', 'GLM_MODEL': 'glm-test', 'ABB_MODEL_PROVIDER': 'glm'}
    target = resolve_model_provider(environ=env).resolve(env)
    assert target.provider_id == 'glm'
    with pytest.raises(MissingSecretError, match='GLM_API_KEY'):
        EnvironmentSecretResolver(env).require(target.credential_env)
    assert resolve_model_provider('deepseek', model='ds-test', environ=env).resolve(env).provider_id == 'deepseek'


def test_missing_model_is_not_a_reason_to_skip_a_configured_key():
    env = {'DEEPSEEK_API_KEY': 'present', 'GLM_API_KEY': 'present', 'GLM_MODEL': 'glm-test'}
    with pytest.raises(InterceptionConfigurationError, match='DEEPSEEK_MODEL'):
        resolve_model_provider(environ=env).resolve(env)


def test_custom_catalog_controls_order_and_new_providers(tmp_path):
    catalog = tmp_path / 'providers.toml'
    catalog.write_text(DEFAULT_PROVIDER_CATALOG.read_text().replace('default = "defuze_server"\n', '').replace(
        'priority = ["openrouter", "deepseek", "glm"]', 'priority = ["private", "glm", "deepseek", "openrouter"]') + '''
[providers.private]
credential_env = "PRIVATE_KEY"
model_env = "PRIVATE_MODEL"
base_url_env = "PRIVATE_URL"
base_url = "https://private.example/v1"
target_plugin = "compatible-json"
''')
    env = {'ABB_MODEL_PROVIDERS_CONFIG': str(catalog), 'OPENROUTER_API_KEY': 'o',
           'DEEPSEEK_API_KEY': 'd', 'GLM_API_KEY': 'g'}
    assert resolve_model_provider(model='chosen', environ=env).resolve(env).provider_id == 'glm'
    env.update(PRIVATE_KEY='p', PRIVATE_MODEL='private-model')
    target = resolve_model_provider(environ=env).resolve(env)
    assert (target.provider_id, target.credential_env, target.base_url) == (
        'private', 'PRIVATE_KEY', 'https://private.example/v1')


@pytest.mark.parametrize('replacement', [
    'priority = ["missing"]', 'priority = ["glm", "glm"]', 'priority = []',
])
def test_invalid_priority_fails_before_selection(tmp_path, replacement):
    catalog = tmp_path / 'providers.toml'
    catalog.write_text(DEFAULT_PROVIDER_CATALOG.read_text().replace(
        'priority = ["openrouter", "deepseek", "glm"]', replacement))
    with pytest.raises(InterceptionConfigurationError, match='priority'):
        resolve_model_provider(environ={'ABB_MODEL_PROVIDERS_CONFIG': str(catalog)})


@pytest.mark.parametrize('url', ['http://unsafe.example', 'https://user:secret@example.com',
                                 'https://example.com?key=secret', 'https://example.com#fragment'])
def test_invalid_target_urls_do_not_expose_secrets(url):
    env = {'DEEPSEEK_API_KEY': 'test', 'DEEPSEEK_MODEL': 'm', 'DEEPSEEK_BASE_URL': url}
    with pytest.raises(InterceptionConfigurationError) as failure:
        resolve_model_provider(environ=env).resolve(env)
    assert url not in str(failure.value)


def test_suite_configuration_records_selected_provider(tmp_path):
    from types import SimpleNamespace
    from agentbench.cli.sessions.configuration import runner_configuration
    from agentbench.harness.scheduling import RetryPolicy
    from agentbench.harness.concurrency import ConcurrencySettings
    factory = SimpleNamespace(model=None, trace_max_bytes=4096,
        environ={'DEEPSEEK_API_KEY': 'test-secret', 'DEEPSEEK_MODEL': 'ds-model'},
        plan=SimpleNamespace(options={}, selection=SimpleNamespace(
            reference=SimpleNamespace(source='directory', name='kuma'), value=object())))
    runner = SimpleNamespace(_runner_factory=factory, retry_policy=RetryPolicy(),
                             concurrency=ConcurrencySettings(max_parallel_cases=1))
    from agentbench.harness.registry import AgentRegistration
    (tmp_path / 'agent.toml').write_text('''schema_version = "defuzex-bench.agent.v2"
framework = "langgraph"
[llm_interception]
trust_plugin = "pem-env"
credentials = [{id = "native", agent_env = "OPENAI_API_KEY", auth_plugin = "bearer-token"}]
''')
    agents = [AgentRegistration('fixture', tmp_path, True, 'ready', 'langgraph', 'fixture')]
    result = runner_configuration(runner, agents)
    assert result['model_provider'] == 'deepseek'
    assert result['model'] == 'ds-model'
    assert result['provider_base_url'] == 'https://api.deepseek.com'
    assert 'test-secret' not in repr(result)
    factory.environ = {}
    with pytest.raises(InterceptionConfigurationError):
        runner_configuration(runner, agents)


@pytest.mark.parametrize('sdk_name', ['kuma', 'local'])
def test_sdk_cli_model_override_applies_to_selected_provider(sdk_name):
    from agentbench.sdk.plugins import evaluation_plan, resolve_sdk
    from agentbench.sdk.runtime import build_evaluation_runner
    runner = build_evaluation_runner(
        evaluation_plan(selection=resolve_sdk(sdk_name)), model='cli-model',
        trace_sink=None, trace_max_bytes=4096,
        environ={'DEEPSEEK_API_KEY': 'test-secret', 'DEEPSEEK_MODEL': 'env-model'})
    environment = runner.context.environ if sdk_name == 'local' else runner.environ
    target = resolve_model_provider(environ=environment).resolve(environment)
    assert (target.provider_id, target.model) == ('deepseek', 'cli-model')


@pytest.mark.parametrize('provider,protocol,expected_path', [
    ('deepseek', 'openai-chat', '/chat/completions'),
    ('deepseek', 'openai-responses', '/responses'),
    ('deepseek', 'anthropic-messages', '/anthropic/v1/messages'),
    ('glm', 'openai-chat', '/api/paas/v4/chat/completions'),
])
def test_host_catalog_reaches_service_target(tmp_path, monkeypatch, provider, protocol, expected_path):
    import json
    from pathlib import Path
    from types import SimpleNamespace
    service = Path(__file__).resolve().parents[1] / 'agentbench/services/model-interceptor/src'
    monkeypatch.syspath_prepend(str(service))
    from defuzex_model_interceptor.config import _target, Route
    from defuzex_model_interceptor.registry import load_targets
    env = {f'{provider.upper()}_API_KEY': 'test-secret', f'{provider.upper()}_MODEL': 'selected'}
    config = InterceptionConfig('pem-env', {}, (), ())
    data, _ = prepare_service_config(config, agent_id='fixture', max_trace_bytes=4096,
        secret_dir=tmp_path, secret_resolver=EnvironmentSecretResolver(env), environ=env)
    target = _target(data['target'])
    request = SimpleNamespace(content=b'{"model":"original","stream":true}', headers={})
    result = load_targets()[target.target_plugin].prepare_request(request,
        route=Route('fixture', (), (), (), (), protocol, 'key'), target=target)
    assert request.path == expected_path
    assert json.loads(request.content)['model'] == 'selected'
    assert result.provider_id == provider


def test_zhipu_serves_openai_and_anthropic_routes_and_is_never_auto_selected():
    env = {'GLM_API_KEY': 'present', 'GLM_MODEL': 'glm-test'}
    assert resolve_model_provider(environ=env).resolve(env).provider_id == 'glm'
    env['ABB_MODEL_PROVIDER'] = 'zhipu'
    target = resolve_model_provider(environ=env).resolve(env)
    assert (target.provider_id, target.base_url, target.credential_env) == (
        'zhipu', 'https://open.bigmodel.cn/api', 'GLM_API_KEY')
    assert dict(target.endpoint_paths) == {'/chat/completions': '/paas/v4/chat/completions',
                                           '/messages': '/anthropic/v1/messages'}
    glm = resolve_model_provider('glm', environ=env).resolve(env)
    assert '/messages' not in glm.endpoint_paths
    override = {**env, 'ZHIPU_API_BASE_URL': 'https://api.z.ai/api'}
    assert resolve_model_provider(environ=override).resolve(override).base_url == 'https://api.z.ai/api'


def test_chat_thinking_is_opt_in_and_reaches_service_config(tmp_path):
    env = {'OPENROUTER_API_KEY': 'test-secret', 'OPENROUTER_MODEL': 'test-model'}
    provider = resolve_model_provider(environ=env)
    assert provider.resolve(env).chat_thinking is None
    env['ABB_CHAT_THINKING'] = 'disabled'
    config = InterceptionConfig('pem-env', MappingProxyType({}),
        (CredentialConfig('native', 'OPENAI_API_KEY', 'bearer-token'),), ())
    data, _ = prepare_service_config(config, agent_id='fixture', max_trace_bytes=4096,
        secret_dir=tmp_path, secret_resolver=EnvironmentSecretResolver(env), environ=env)
    assert data['target']['chat_thinking'] == 'disabled'
    env['ABB_CHAT_THINKING'] = 'typo'
    with pytest.raises(InterceptionConfigurationError, match='ABB_CHAT_THINKING'):
        provider.resolve(env)
