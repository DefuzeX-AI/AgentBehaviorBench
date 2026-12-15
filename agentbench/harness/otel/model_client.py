"""Measure calls inside the target process at an instrumented SDK method.

This is an ABB client span. It records the response delivered at this boundary,
not agent-internal work or tool execution. Never read interceptor artifacts.
"""
import json
import os
import secrets
import time
import urllib.request
from urllib.parse import urlsplit

from agentbench.trajectory.content import model_output


def enabled(env):
    return (env.get("ABB_OTEL_MODEL_CLIENT") == "1"
            and env.get("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT") == "true"
            and bool(env.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")))


def _decode(data):
    if data.lstrip().startswith(b"{"):
        return json.loads(data)
    events = []
    for line in data.splitlines():
        if line.startswith(b"data:"):
            value = line[5:].strip()
            if value and value != b"[DONE]":
                events.append(json.loads(value))
    return {"events": events}


def _attributes(request, response):
    reply = model_output(response)
    if not reply.get("finish_reason") or reply["finish_reason"] in ("error", "failed", "incomplete"):
        return {}
    parts = [{"type": k, "content": reply[k]} for k in ("reasoning", "text") if reply.get(k)]
    parts.extend({"type": "tool_call", **item} for item in reply["tool_calls"])
    if not parts:
        return {}
    usage = reply.get("usage") or {}
    return {
        "abb.capture.boundary": "provider_client",
        "gen_ai.operation.name": "chat",
        "gen_ai.request.model": request.get("model"),
        "gen_ai.input.messages": request.get("messages", request.get("input")),
        "gen_ai.system_instructions": request.get("instructions", request.get("system")),
        "gen_ai.tool.definitions": request.get("tools"),
        "gen_ai.response.model": reply.get("model"),
        "gen_ai.output.messages": [{"role": "assistant", "parts": parts, "finish_reason": reply["finish_reason"]}],
        "gen_ai.usage.input_tokens": usage.get("prompt_tokens", usage.get("input_tokens")),
        "gen_ai.usage.output_tokens": usage.get("completion_tokens", usage.get("output_tokens")),
    }


def _value(value):
    if type(value) is int:
        return {"intValue": str(value)}
    return {"stringValue": value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}


class ModelCall:
    """One bounded streaming observation. No HTTP headers or credentials are captured."""

    def __init__(self, body, scope):
        self.body = body if body and enabled(os.environ) else None
        self.scope = scope
        self.start = time.time_ns()
        self.data = bytearray()

    def feed(self, chunk):
        if self.body:
            if len(self.data) + len(chunk) > 16 * 1024 * 1024:
                self.body = None
                self.data.clear()
            else:
                self.data.extend(chunk)

    def finish(self):
        if not self.body:
            return
        end = time.time_ns()
        body, self.body = self.body, None
        try:
            request = json.loads(body)
            if not isinstance(request, dict) or not request.get("model"):
                return
            attrs = _attributes(request, _decode(bytes(self.data)))
            if not attrs:
                return
            span = {"name": "chat " + request["model"], "kind": 3,
                    "startTimeUnixNano": str(self.start), "endTimeUnixNano": str(end),
                    "traceId": secrets.token_hex(16), "spanId": secrets.token_hex(8),
                    "attributes": [{"key": k, "value": _value(v)} for k, v in attrs.items() if v is not None]}
            scope = {"name": "abb.instrumentation." + self.scope}
            batch = {"resourceSpans": [{"scopeSpans": [{"scope": scope, "spans": [span]}]}]}
            endpoint = os.environ["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"]
            if urlsplit(endpoint).hostname != "127.0.0.1":
                return
            post = urllib.request.Request(endpoint, data=json.dumps(batch).encode(),
                                          headers={"Content-Type": "application/json"})
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(post, timeout=2) as result:
                result.read()
        except (ValueError, TypeError, KeyError, AttributeError, OSError):
            # Telemetry is observational. A missing export must stay visible as a gap.
            return
