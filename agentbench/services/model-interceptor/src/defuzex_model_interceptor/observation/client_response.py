"""Opt-in evidence of what the interceptor handed to the Agent's transport.

Chunk lengths refer to forwarded bytes. Decode a copy for structured evidence
and keep the original HTTP text, including incomplete and terminal frames.
"""
import codecs
from contextlib import suppress
import json
import re
import struct
import time
from urllib.parse import unquote

from . import events
from .capture import ResponseCapture


def _enabled(flow):
    meta = flow.metadata
    return (events.client_capture_enabled() and "defuzex_call_id" in meta
            and not meta.get("abb_client_recorded") and not meta.get("abb_tool")
            and not meta.get("observe_auxiliary") and not getattr(meta.get("wire"), "auxiliary", False))


class _Stream:
    """Spool the body separately from the ordered chunk sizes and timings."""

    def __init__(self, threshold):
        self.chunks = []
        self.elapsed_ms = []
        try:
            self.capture = ResponseCapture(threshold)
        except OSError:
            self.capture = None

    def write(self, data, started):
        self.chunks.append(len(data))
        self.elapsed_ms.append(round((time.monotonic() - started) * 1000, 3))
        if self.capture is not None:
            try:
                self.capture.write(data)
            except (OSError, ValueError):
                with suppress(OSError):
                    self.capture.close()
                self.capture = None


def track_stream(interceptor, flow, callback):
    """Observe only callback output. Buffered frames and rejected input never count."""
    if not _enabled(flow):
        return callback
    stream = _Stream(interceptor.config.max_trace_bytes)
    flow.metadata["abb_client_stream"] = stream

    def forward(chunk):
        try:
            data = callback(chunk)
        except Exception:
            record(interceptor, flow, gap="stream_processing_failed")
            raise
        if flow.metadata.get("defuzex_stream_failed"):  # gRPC returns a status trailer.
            record(interceptor, flow, gap="stream_processing_failed")
        elif not flow.metadata.get("abb_client_recorded"):
            if data:
                stream.write(data, flow.metadata["defuzex_started"])
            if not chunk:
                record(interceptor, flow)
        return data
    return forward


def record(interceptor, flow, *, gap=None, client_closed_early=False):
    """Emit once, or leave the candidate for the interactive release gate."""
    if not _enabled(flow):
        return
    meta = flow.metadata
    meta["abb_client_recorded"] = True
    stream = meta.pop("abb_client_stream", None)
    fields = dict(call_id=meta["defuzex_call_id"], agent_id=interceptor.config.agent_id,
                  status=None, content_type="", body=None, body_bytes=None, redacted=False,
                  streaming=stream is not None, complete=False,
                  chunks=stream.chunks if stream else [], elapsed_ms=stream.elapsed_ms if stream else [])
    if gap:
        fields["gap"] = gap
    if client_closed_early:
        fields["client_closed_early"] = True
    try:
        if flow.response is not None and (stream or not gap):
            fields["status"] = flow.response.status_code
            fields["content_type"] = flow.response.headers.get("content-type", "")
        if stream is not None:
            if stream.capture is None:
                fields["gap"] = "capture_failed"
            else:
                raw = stream.capture.finish()
                response = flow.response.copy()
                response.raw_content = raw
                _describe(fields, response, meta)
        elif not gap and flow.response is not None:
            _describe(fields, flow.response, meta)
    except Exception:
        # A decoding or storage failure must never alter the forwarded reply.
        fields.update(gap="capture_failed", body=None, complete=False)
        fields.pop("client_payload", None)
    if meta.get("abb_capture_pending"):
        fields["buffered"] = True
        meta["abb_capture_candidate"] = fields
    else:
        try:
            events.emit("client_response", **fields)
        except (OSError, UnicodeError):
            # A closed trace pipe cannot be reported over that same pipe.
            pass


def _json(text):
    try:
        return json.loads(text)
    except ValueError:
        return None


def _frames(text, *, sse):
    """Parse event data separately, without rebuilding the captured body."""
    payloads = []
    for frame in re.split(r"\r\n\r\n|\n\n|\r\r" if sse else r"\r\n|\r|\n", text):
        if sse:
            frame = "\n".join(line[5:].removeprefix(" ") for line in re.split(r"\r\n|\r|\n", frame)
                              if line.startswith("data:"))
        if frame.strip() and frame.strip() != "[DONE]":
            payload = _json(frame)
            if payload is not None:
                payloads.append(payload)
    return {"events": payloads}


def _drop_binary_fields(proto, found):
    # Protobuf's JSON conversion silently encodes bytes fields as base64.
    for field, value in proto.ListFields():
        if field.type == field.TYPE_BYTES:
            proto.ClearField(field.name)
            found.add(field.name)
        elif field.type == field.TYPE_MESSAGE:
            for child in value if field.is_repeated else (value,):
                if hasattr(child, "ListFields"):
                    _drop_binary_fields(child, found)


def _grpc_json(data, response, meta, omitted):
    """Decode supported Gemini frames. Never archive opaque binary as base64.

    Unknown and binary fields are left out and named in ``omitted``. The rest
    of the reply is kept.
    """
    from model.google.grpc import GenerateContentResponse, MAX_MESSAGE
    from .body import prepare_body

    if not (getattr(meta.get("wire"), "grpc", False) or meta.get("observe_protocol") == "gemini-grpc"):
        raise ValueError("Unsupported RPC")
    offset, messages = 0, []
    while offset < len(data):
        flag, size = struct.unpack_from(">BI", data, offset)
        offset += 5
        if flag not in (0, 1) or size > MAX_MESSAGE or offset + size > len(data):
            raise ValueError("Invalid gRPC frame")
        frame = data[offset:offset + size]
        offset += size
        if flag:
            decoded = prepare_body(frame, encoding=response.headers["grpc-encoding"],
                                   limit=MAX_MESSAGE, complete=True, redact=lambda body: body)
            if not decoded.complete:
                raise ValueError("Invalid compressed gRPC frame")
            frame = decoded.body
        message = GenerateContentResponse.deserialize(frame)
        proto = GenerateContentResponse.pb(message)
        original = proto.SerializeToString()
        proto.DiscardUnknownFields()
        if original != proto.SerializeToString():
            omitted.add("unknown_fields")
        _drop_binary_fields(proto, omitted)
        messages.append(json.loads(GenerateContentResponse.to_json(
            message, preserving_proto_field_name=False, always_print_fields_with_no_presence=False)))
    return messages


def _describe(fields, response, meta):
    media = response.headers.get("content-type", "")
    encoding = response.headers.get("content-encoding")
    if encoding:
        fields["content_encoding"] = encoding
    data = response.content
    if data is None:
        fields["gap"] = "missing_body"
        return
    fields["body_bytes"] = len(data)
    media = media.lower().partition(";")[0].strip()
    if media.startswith("application/grpc"):
        trailers = response.trailers or response.headers
        for header in ("grpc-status", "grpc-message"):
            if header in trailers:
                fields[header.replace("-", "_")] = unquote(trailers[header])
        if data:
            omitted = set()
            try:
                messages = _grpc_json(data, response, meta, omitted)
            except (ValueError, KeyError, struct.error):
                fields["gap"] = "unsupported_grpc"
                return
            if omitted:
                fields["omitted_fields"] = sorted(omitted)
            payload = messages if fields["streaming"] or len(messages) != 1 else messages[0]
            fields.update(body_representation="grpc_json", body=json.dumps(payload, ensure_ascii=False),
                          client_payload=payload, complete="gap" not in fields)
            return
    try:
        text = codecs.getincrementaldecoder("utf-8")().decode(data, final="gap" not in fields)
    except UnicodeDecodeError:
        fields["gap"] = "unsupported_binary"
        return
    if "\0" in text or (data and media == "application/octet-stream"):
        fields["gap"] = "unsupported_binary"
        return
    if media in {"text/event-stream", "application/x-ndjson", "application/ndjson"}:
        payload = _frames(text, sse=media == "text/event-stream")
    else:
        payload = _json(text)
    fields.update(body=text, complete="gap" not in fields)
    if payload is not None:
        fields["client_payload"] = payload
