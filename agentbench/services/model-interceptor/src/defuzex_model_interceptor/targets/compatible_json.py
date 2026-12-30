"""Prepare model requests for the configured JSON API endpoint."""
from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from urllib.parse import urlsplit
from ..config import Route, Target
from ..contracts import PreparedTargetRequest, WireStrategy
from ..error import TargetRoutingError


class CompatibleJSONTarget:
    name = "compatible-json"

    def __init__(self, wires: Mapping[str, Callable[[], WireStrategy]]):
        self.wires = wires

    def _prepare_payload(self, payload: dict, *, route: Route, target: Target) -> None:
        """Apply target options before serialization and evidence capture."""
        payload["model"] = target.model

    def prepare_request(
        self,
        request: object,
        *,
        route: Route,
        target: Target,
    ) -> PreparedTargetRequest:
        try:
            wire = self.wires[route.protocol_plugin]()
            endpoint = wire.endpoint
        except KeyError as exc:
            raise TargetRoutingError(
                f"{target.provider_id} does not support source protocol {route.protocol_plugin!r}"
            ) from exc

        if target.endpoint_paths is not None:
            if endpoint not in target.endpoint_paths:
                raise TargetRoutingError(
                    f"{target.provider_id} does not support endpoint {endpoint!r}"
                )
            endpoint = target.endpoint_paths[endpoint]

        try:
            source, payload = wire.decode(request)
        except (ValueError, KeyError, TypeError) as exc:
            raise TargetRoutingError(str(exc)) from exc
        source_model = wire.source_model
        self._prepare_payload(payload, route=route, target=target)
        # Explicit deployment option for Chat APIs supporting thinking.type.
        # Retain source_payload for audit and leave other protocols untouched.
        if target.chat_thinking is not None and wire.endpoint == "/chat/completions":
            payload["thinking"] = {"type": target.chat_thinking}
        parsed = urlsplit(target.base_url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise TargetRoutingError("Target base URL must use HTTPS")
        base_path = parsed.path.rstrip("/")
        target_path = f"{base_path}{endpoint}"

        setattr(request, "scheme", "https")
        setattr(request, "host", parsed.hostname)
        setattr(request, "port", parsed.port or 443)
        setattr(request, "path", target_path)
        setattr(
            request,
            "content",
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            ),
        )
        headers = getattr(request, "headers")
        headers["content-type"] = "application/json"
        headers["accept-encoding"] = "identity"
        for key in list(headers):
            if key.lower().startswith("grpc-") or key.lower() in {"te", "x-goog-request-params", "content-encoding"}:
                headers.pop(key, None)
        headers["host"] = parsed.netloc
        for key, value in target.headers.items():
            headers[key] = value

        return PreparedTargetRequest(
            provider_id=target.provider_id,
            source_model=source_model,
            target_model=target.model,
            host=parsed.hostname,
            path=target_path,
            payload=payload,
            source_payload=source,
            wire=wire,
        )
