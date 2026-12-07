"""Explicit text/image Gemini → OpenAI Chat and text response conversion.

Unsupported semantics fail closed instead of silently degrading a research run.
Google GAPIC REST streaming expects a JSON array; alt=sse clients expect SSE.
"""


from defuzex_model_interceptor.transport.json import json_bytes, json_request
from defuzex_model_interceptor.transport.sse import DEFAULT_MAX_EVENT_BYTES, SSEDecoder
from defuzex_model_interceptor.contracts import SourceSignature


def _text(parts):
    if not isinstance(parts, list) or any(not isinstance(p, dict) or set(p) != {"text"}
                                          or not isinstance(p["text"], str) for p in parts):
        raise ValueError("Only text Gemini parts are supported")
    return "".join(p["text"] for p in parts)


def _content(parts):
    import base64
    if not isinstance(parts, list) or not parts:
        raise ValueError('Gemini content parts must be a non-empty list')
    result = []
    for part in parts:
        if not isinstance(part, dict):
            raise ValueError('Invalid Gemini content part')
        if set(part) == {'text'} and isinstance(part['text'], str):
            result.append({'type': 'text', 'text': part['text']})
        elif set(part) == {'inlineData'}:
            value = part['inlineData']
            if not isinstance(value, dict) or set(value) != {'mimeType', 'data'}:
                raise ValueError('Invalid Gemini inline image')
            mime, data = value['mimeType'], value['data']
            if mime not in ('image/png', 'image/jpeg', 'image/webp', 'image/gif') or not isinstance(data, str):
                raise ValueError('Only inline image data is supported')
            try:
                if not base64.b64decode(data, validate=True):
                    raise ValueError('Empty inline image')
            except (ValueError, TypeError) as exc:
                raise ValueError('Invalid base64 inline image') from exc
            result.append({'type': 'image_url', 'image_url': {'url': f'data:{mime};base64,{data}'}})
        else:
            raise ValueError('Unsupported Gemini part; use text or inlineData images (private file references cannot cross providers)')
    return ''.join(part['text'] for part in result) if all(part['type'] == 'text' for part in result) else result


def request_to_chat(payload, *, streaming):
    allowed = {"contents", "systemInstruction", "generationConfig", "model", "tools", "toolConfig", "safetySettings"}
    if set(payload) - allowed or payload.get("safetySettings"):
        raise ValueError("Unsupported Gemini safety settings or request fields")
    messages = []
    system = payload.get("systemInstruction")
    if system:
        if set(system) - {"parts", "role"}:
            raise ValueError("Unsupported systemInstruction fields")
        messages.append({"role": "system", "content": _text(system["parts"])})
    from .functions import history, declarations
    messages.extend(history(payload.get('contents', []), _content))
    if not messages:
        raise ValueError("Gemini contents are required")
    result = {"messages": messages, "stream": streaming}
    result.update(declarations(payload))
    if streaming:
        result["stream_options"] = {"include_usage": True}
    mapping = {"temperature": "temperature", "topP": "top_p", "maxOutputTokens": "max_tokens",
               "stopSequences": "stop", "candidateCount": "n", "presencePenalty": "presence_penalty",
               "frequencyPenalty": "frequency_penalty", "seed": "seed", "topK": "top_k"}
    from .generation import generation_options
    config, options = generation_options(payload.get("generationConfig", {}))
    result.update(options)
    if set(config) - mapping.keys():
        raise ValueError(f"Unsupported Gemini generation parameters: {sorted(set(config) - mapping.keys())}")
    if config.get("candidateCount", 1) != 1:
        raise ValueError("Only one Gemini candidate is currently supported")
    result.update({mapping[k]: v for k, v in config.items()})
    return result


def response_from_chat(payload, *, status=200):
    if not isinstance(payload, dict):
        raise ValueError("Upstream response must be a JSON object")
    if status >= 400 or "error" in payload:
        error = payload.get("error", {})
        return {"error": {"code": status if status >= 400 else 502,
                          "message": error.get("message", str(error)) if isinstance(error, dict) else str(error),
                          "status": "RESOURCE_EXHAUSTED" if status == 429 else "INTERNAL"}}
    candidates = []
    if "choices" not in payload and not payload.get("usage"):
        raise ValueError("Upstream response has no choices or usage")
    reasons = {"stop": "STOP", "length": "MAX_TOKENS", "content_filter": "SAFETY", "tool_calls": "STOP"}
    for choice in payload.get("choices", []):
        message = choice.get("message", choice.get("delta", {}))
        if message.get("function_call"):
            raise ValueError("Legacy upstream function_call is unsupported")
        text = message.get("content") or ""
        if not isinstance(text, str):
            raise ValueError("Upstream content must be text")
        from .functions import call_part
        parts = [{"text": text}] if text else []
        reasoning = message.get('reasoning_content', message.get('reasoning'))
        if reasoning:
            if not isinstance(reasoning, str):
                raise ValueError('Upstream reasoning must be text')
            parts.insert(0, {'text': reasoning, 'thought': True})
        parts.extend(call_part(call) for call in message.get('tool_calls', []))
        candidate = {"index": choice.get("index", 0),
                     "content": {"role": "model", "parts": parts}}
        reason = choice.get("finish_reason")
        if reason:
            if reason not in reasons:
                raise ValueError(f"Unsupported upstream finish reason: {reason}")
            candidate["finishReason"] = reasons[reason]
        candidates.append(candidate)
    result = {"candidates": candidates}
    usage = payload.get("usage")
    if usage:
        result["usageMetadata"] = {"promptTokenCount": usage.get("prompt_tokens", 0),
                                   "candidatesTokenCount": usage.get("completion_tokens", 0),
                                   "totalTokenCount": usage.get("total_tokens", 0)}
    return result


class GeminiStream:
    """Backward-compatible facade over the shared framing/translation engine."""
    def __init__(self, *, sse=False, max_event_bytes=DEFAULT_MAX_EVENT_BYTES):
        wire = GeminiWire()
        wire.sse = sse
        self._stream = GeminiWireStream(wire)
        self._stream.parser.maximum = max_event_bytes

    def feed(self, chunk):
        return self._stream.feed(chunk)


class GeminiWire:
    endpoint = "/chat/completions"
    response_type = "application/json"
    passthrough = False

    def __init__(self, grpc=False):
        self.grpc, self.sse = grpc, False
        if grpc:
            paths = tuple("/google.ai.generativelanguage.v1beta.GenerativeService/" + method
                          for method in ("GenerateContent", "StreamGenerateContent"))
        else:
            paths = tuple(f"/{version}/models/*:{method}" for version in ("v1", "v1beta")
                          for method in ("generateContent", "streamGenerateContent"))
        self.signature = SourceSignature(paths, "google-api-key",
                                         "application/grpc" if grpc else "application/json")

    @property
    def stream_type(self):
        return "text/event-stream" if self.sse else "application/json"

    def decode(self, request):
        if self.grpc:
            from .grpc import unpack_request
            if not request.headers.get("content-type", "").startswith("application/grpc"):
                raise ValueError("Expected gRPC content type")
            source = unpack_request(request.content, request.headers.get("grpc-encoding", "identity"))
            method = request.path.rsplit("/", 1)[-1]
            if method not in {"GenerateContent", "StreamGenerateContent"}:
                raise ValueError("Unsupported Gemini RPC")
            self.streaming = method == "StreamGenerateContent"
            self.source_model = source.get("model")
        else:
            source = json_request(request)
            self.streaming = ":streamGenerateContent" in request.path
            self.sse = "alt=sse" in request.path
            self.source_model = request.path.split("/models/", 1)[-1].split(":", 1)[0]
        return source, request_to_chat(source, streaming=self.streaming)

    def requirements(self, request):
        from model.inputs import conversation_input
        _, payload = self.decode(request)
        return 'generation', conversation_input(payload)

    def response(self, payload, status):
        return response_from_chat(payload, status=status)

    def encode_response(self, payload):
        if self.grpc:
            from .grpc import pack_response
            return pack_response(payload)
        return json_bytes(payload)

    def stream(self):
        return GeminiWireStream(self)


class GeminiWireStream:
    def __init__(self, wire):
        self.wire = wire
        self.parser = SSEDecoder()
        self.first = True
        self.calls = {}

    def feed(self, chunk):
        output = bytearray()
        for event in self.parser.feed(chunk):
            from .functions import merge_stream_calls
            event = merge_stream_calls(event, self.calls)
            payload = response_from_chat(event)
            if self.wire.grpc:
                from .grpc import pack_response
                output.extend(pack_response(payload))
            elif self.wire.sse:
                output.extend(b"data: " + json_bytes(payload) + b"\n\n")
            else:
                output.extend((b"[" if self.first else b",") + json_bytes(payload))
            self.first = False
        if not chunk and any(self.calls.values()):
            raise ValueError('Incomplete upstream function call stream')
        if not chunk and not self.wire.grpc and not self.wire.sse:
            output.extend(b"[]" if self.first else b"]")
        return bytes(output)
