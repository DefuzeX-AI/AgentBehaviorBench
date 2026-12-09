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
