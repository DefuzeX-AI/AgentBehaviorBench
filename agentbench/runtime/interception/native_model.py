"""Apply default model selection and explicit per-Agent provider pins."""
from dataclasses import replace
import re
from urllib.parse import urlsplit

from .config import InterceptionConfigurationError, RouteConfig, ToolRouteConfig
from .providers import (ConfiguredModelProvider, DeferredModelTargetProvider,
                        ModelClientConfig, resolve_model_provider)
from .target_routing import _validate_target
from .policy import acp_model_mode

KEY_ENV = 'ABB_AGENT_MODEL_API_KEY'
BASE_ENV = 'ABB_AGENT_MODEL_BASE_URL'
MODEL_ENV = 'ABB_AGENT_MODEL'
PROVIDER_ENV = 'ABB_AGENT_MODEL_PROVIDER'
ENV_KEYS = (KEY_ENV, BASE_ENV, MODEL_ENV, PROVIDER_ENV)


def model_declaration(manifest):
    """No provider inherits run defaults; native integrations declare a fixed provider."""
    declaration = manifest.get('model', {})
    if not isinstance(declaration, dict) or set(declaration) - {'provider', 'source', 'reason', 'metadata_paths', 'client'}:
        raise InterceptionConfigurationError('model accepts provider, source, reason, metadata_paths and client')
    provider = declaration.get('provider')
    if 'provider' in declaration and (not isinstance(provider, str)
            or not re.fullmatch(r'[a-z][a-z0-9_-]*', provider)):
        raise InterceptionConfigurationError('model.provider must be a lowercase provider name')
    if 'source' in declaration and declaration['source'] not in ('native', 'replace'):
        raise InterceptionConfigurationError('Omit model.source for default selection; explicit wire integrations use source="native" or source="replace"')
    observed = manifest.get('framework') == 'acp'
    source = 'shared' if observed else 'replace'
    if 'llm_interception' not in manifest:
        source = 'direct'
    if declaration.get('source') == 'native':
        if not observed or not provider:
            raise InterceptionConfigurationError('Native model integration requires ACP and an explicit model.provider')
        source = 'native'
    elif declaration.get('source') == 'replace':
        if 'llm_interception' not in manifest:
            raise InterceptionConfigurationError('Replacement requires llm_interception')
        source = 'replace'
    elif provider and source == 'direct':
        raise InterceptionConfigurationError('A model.provider pin requires a model integration')
    if 'reason' in declaration and (not isinstance(declaration['reason'], str) or not declaration['reason'].strip()):
        raise InterceptionConfigurationError('model.reason must be non-empty text')
    paths = declaration.get('metadata_paths', [])
    if not isinstance(paths, list) or any(path != '/models' for path in paths) or len(paths) > 1:
        raise InterceptionConfigurationError('model.metadata_paths supports only ["/models"]')
    if 'client' in declaration:
        client = declaration['client']
        if source != 'shared' or paths or provider:
            raise InterceptionConfigurationError('model.client requires shared ACP without provider pin or metadata paths')
        if (not isinstance(client, dict) or set(client) != {'provider', 'model'}
                or not all(isinstance(v, str) and v and not any(c.isspace() for c in v) for v in client.values())
                or not re.fullmatch(r'[a-z][a-z0-9_-]*', client['provider'])):
            raise InterceptionConfigurationError('model.client requires a provider and model ID')
    if source == 'shared':
        section = manifest['llm_interception']
        if not isinstance(section, dict):
            raise InterceptionConfigurationError('llm_interception must be a table')
        if section.get('routes') or section.get('credentials') or section.get('environment'):
            raise InterceptionConfigurationError('Default ACP model routes and credentials are resolved at runtime; remove static overrides or declare a fixed native integration')
        runtime = manifest.get('runtime', {})
        declared = {key for field in ('env_keys', 'secret_env_keys', 'optional_secret_env_keys', 'worker_env_keys')
                    for key in runtime.get(field, [])}
        if declared.intersection(ENV_KEYS):
            raise InterceptionConfigurationError('ABB_AGENT_MODEL variables are runtime-owned; do not declare them as inputs')
    elif paths:
        raise InterceptionConfigurationError('model.metadata_paths requires shared model selection')
    return source, tuple(paths)


def select_model_provider(manifest, environ, fallback=None):
    """Per-Agent pins win over run-level provider choices, without changing shared state."""
    source, _ = model_declaration(manifest)
    provider = manifest.get('model', {}).get('provider')
    if source in ('native', 'direct') or not provider:
        return fallback
    if environ.get('ABB_MODEL_ROUTING_CONFIG', '').strip():
        raise InterceptionConfigurationError('A fixed model.provider cannot be combined with multi-target routing')
    model = fallback.model if isinstance(fallback, DeferredModelTargetProvider) else None
    return resolve_model_provider(provider, model=model, environ=environ)


def resolve_shared_model(manifest, environ, model_provider=None):
    if model_declaration(manifest)[0] != 'shared':
        return None
    if environ.get('ABB_MODEL_ROUTING_CONFIG', '').strip():
        raise InterceptionConfigurationError('Shared native Agents use one model; multi-target routing is only supported in replacement mode')
    target = (select_model_provider(manifest, environ, model_provider) or resolve_model_provider(environ=environ)).resolve(environ)
    _validate_target(target)
    profile = manifest.get('model', {}).get('client')
    if profile:
        # A restricted client can speak its native dialect to the proxy. Never
        # replace the selected destination, its credentials or its model ID.
        if acp_model_mode() == 'replace':
            client = ConfiguredModelProvider(profile['provider'], profile['model']).resolve(environ)
            _validate_target(client)
            client = _chat_endpoint(client)
            return replace(target, client=ModelClientConfig(client.provider_id, client.model, client.base_url))
        if (target.provider_id, target.model) != (profile['provider'], profile['model']):
            raise InterceptionConfigurationError('Observe mode requires the exact model.client provider and model')
    if target.client is not None:
        if acp_model_mode() != 'replace':
            raise InterceptionConfigurationError('A separate upstream target requires replacement mode')
        return target
    return _chat_endpoint(target)


def _chat_endpoint(target):
    if target.target_plugin not in ('openrouter', 'compatible-json'):
        raise InterceptionConfigurationError('Shared native Agents require an OpenAI Chat Completions compatible provider')
    if target.chat_thinking is not None:
        raise InterceptionConfigurationError('ABB_CHAT_THINKING is only supported in replacement mode')
    if target.headers:
        raise InterceptionConfigurationError('Shared native launchers do not support custom provider headers; remove header overrides')
    endpoint = (target.endpoint_paths or {}).get('/chat/completions', '/chat/completions')
    if target.endpoint_paths is not None and '/chat/completions' not in target.endpoint_paths:
        raise InterceptionConfigurationError('Selected provider does not declare a Chat Completions endpoint')
    if not endpoint.endswith('/chat/completions'):
        raise InterceptionConfigurationError('Shared native launchers require an endpoint ending in /chat/completions')
    # Native OpenAI clients append /chat/completions. Preserve the catalog prefix.
    base = target.base_url.rstrip('/') + endpoint[:-len('/chat/completions')]
    parsed = urlsplit(base)
    if any(c in (parsed.hostname + parsed.path) for c in '*?[]') or any(c.isspace() for c in base):
        raise InterceptionConfigurationError('Shared model URL must name an exact host and path without wildcards')
    return replace(target, base_url=base, endpoint_paths=None)


def model_environment(target, secret_resolver):
    # Fail early for missing credentials, but replacement keys stay host-side.
    key = secret_resolver.require(target.credential_env)
    client = target.client or target
    environment = {BASE_ENV: client.base_url, MODEL_ENV: client.model, PROVIDER_ENV: client.provider_id}
    if acp_model_mode() == 'observe':
        environment[KEY_ENV] = key
    return environment


def bind_model_routes(interception, target, metadata_paths=()):
    if target is None:
        return interception
    if interception is None:
        raise InterceptionConfigurationError('Shared models require interception')
    credential = 'shared' if interception.mode == 'replace' else ''
    parsed = urlsplit((target.client or target).base_url)
    route = RouteConfig('shared-openai-chat', (parsed.hostname,), (parsed.port or 443,),
                        ('POST',), (parsed.path.rstrip('/') + '/chat/completions',), 'openai-chat', credential)
    metadata = tuple(ToolRouteConfig((parsed.hostname,), (parsed.port or 443,), ('GET',),
                                    (parsed.path.rstrip('/') + path,), 'metadata') for path in metadata_paths)
    routes = (route,)
    if target.client is not None and '/responses' in (target.endpoint_paths or {}):
        routes += (replace(route, route_id='shared-openai-responses',
                           path_patterns=(parsed.path.rstrip('/') + '/responses',),
                           protocol_plugin='openai-responses'),)
    if target.client is not None and metadata_paths:
        if target.provider_id != 'defuze_server' or interception.mode != 'replace':
            raise InterceptionConfigurationError('Separate model targets do not support native metadata forwarding')
        # The optional picker targets the client URL. Never forward requests or
        # credentials there when the actual model lives behind the gateway.
        metadata = ()
    return replace(interception, routes=routes, tool_routes=interception.tool_routes + metadata)
