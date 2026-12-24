"""Reuse native wire conversion while owning Defuze access and billing headers."""
from urllib.parse import urlsplit
from uuid import uuid4
from ..targets.compatible_json import CompatibleJSONTarget
from . import access
from .config import PROTOCOLS, validate


class DefuzeServerTarget(CompatibleJSONTarget):
    name = 'defuze_server'

    def _prepare_payload(self, payload, *, route, target):
        super()._prepare_payload(payload, route=route, target=target)
        if (route.protocol_plugin == 'openai-responses'
                and urlsplit(target.base_url).path.rstrip('/').endswith('/deepseek')):
            payload.pop('prompt_cache_key', None)
            payload.pop('client_metadata', None)
            if payload.get('text') == {}:
                del payload['text']
            return
        if (route.protocol_plugin == 'openai-chat'
                and urlsplit(target.base_url).path.rstrip('/').endswith('/deepseek')):
            # The gateway owns caching and session identity. Preserve the original
            # client payload in the trace, normalize only the outbound copy.
            payload.pop('prompt_cache_key', None)
            payload.pop('session_id', None)
            metadata = payload.get('metadata')
            if isinstance(metadata, dict) and set(metadata) == {'session_id'}:
                del payload['metadata']
            if payload.get('store') is False:
                del payload['store']
            if payload.get('reasoning_split') is True:
                del payload['reasoning_split']
            if 'max_completion_tokens' in payload and (
                    'max_tokens' not in payload or payload['max_tokens'] == payload['max_completion_tokens']):
                payload['max_tokens'] = payload.pop('max_completion_tokens')
            template = payload.get('chat_template_kwargs')
            if (isinstance(template, dict) and set(template) == {'enable_thinking'}
                    and isinstance(template['enable_thinking'], bool)
                    and 'enable_thinking' not in payload and 'thinking' not in payload):
                payload['enable_thinking'] = payload.pop('chat_template_kwargs')['enable_thinking']
            if isinstance(payload.get('enable_thinking'), bool) and 'thinking' not in payload:
                payload['thinking'] = {'type': 'enabled' if payload.pop('enable_thinking') else 'disabled'}
            reasoning = payload.get('reasoning')
            if isinstance(reasoning, dict) and set(reasoning) == {'enabled'} and isinstance(reasoning['enabled'], bool):
                thinking = {'type': 'enabled' if reasoning['enabled'] else 'disabled'}
                if 'thinking' not in payload or payload['thinking'] == thinking:
                    payload['thinking'] = thinking
                    del payload['reasoning']
            if isinstance(reasoning, dict) and set(reasoning) == {'effort'} and 'reasoning_effort' not in payload:
                payload['reasoning_effort'] = payload.pop('reasoning')['effort']
            return
        if route.protocol_plugin not in ('gemini-content', 'gemini-grpc'):
            return

        # Gemini's top-k and reasoning object have no direct Chat gateway fields.
        payload.pop('top_k', None)
        reasoning = payload.pop('reasoning', None)
        if not reasoning or not urlsplit(target.base_url).path.rstrip('/').endswith('/deepseek'):
            return
        # A positive thinking budget enables reasoning. It is separate from the output limit.
        if 'enabled' in reasoning or 'max_tokens' in reasoning:
            enabled = reasoning.get('enabled', True)
            payload['thinking'] = {'type': 'enabled' if enabled else 'disabled'}
        if 'effort' in reasoning:
            payload['reasoning_effort'] = reasoning['effort']

    def preflight(self, target, secrets):
        validate(target)
        if not secrets or any(not key for key in secrets):
            raise access.AccessError('credential_missing')
        for secret in set(secrets):
            access.check(target.base_url, secret)

    def prepare_request(self, request, *, route, target):
        validate(target)
        if route.protocol_plugin not in PROTOCOLS:
            raise ValueError('Unsupported Defuze model protocol: ' + route.protocol_plugin)
        prepared = super().prepare_request(request, route=route, target=target)
        # Created once per prepared outbound request; transport retries reuse it.
        # An independent Agent retry is a new request, not a deduplication claim.
        request.headers['Idempotency-Key'] = str(uuid4())
        return prepared
