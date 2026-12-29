"""Opt-in chat checkpoints between a validated request and client delivery."""

from __future__ import annotations

import asyncio
from pathlib import Path

from ..error import ErrorCode
from ..observation import client_response, events


def _model_request(flow) -> bool:
    # Only the mode handler can authorize a call. These are the two paths
    # which emit llm_request after routing and (for replacement) authentication.
    metadata = flow.metadata
    if flow.response is not None or metadata.get("abb_tool") or not metadata.get("defuzex_call_id"):
        return False
    wire = metadata.get("wire")
    if wire is not None:
        return not getattr(wire, "auxiliary", False)
    return bool(metadata.get("observe_protocol") and not metadata.get("observe_auxiliary"))


def _signal(ready: Path, failed: Path) -> str | None:
    if failed.is_file():
        return "host_failed"
    if ready.is_file():
        return "ready"
    return None


class CaptureGate:
    """Wait for host-owned marker files per call, without stalling other flows."""

    def __init__(self, handler, directory: Path, *, timeout: float = 15.0):
        if not directory.is_absolute():
            raise ValueError("Capture directory must be absolute")
        self.handler = handler
        self.directory = directory
        self.timeout = timeout

    def running(self):
        config = self.handler.config
        events.emit("capture_gate_ready", agent_id=config.agent_id, mode=config.mode)
        self.handler.running()

    async def request(self, flow):
        self.handler.request(flow)
        if _model_request(flow):
            flow.metadata["abb_capture_pending"] = True
            await self._wait(flow, "request")

    def responseheaders(self, flow):
        if not flow.metadata.get("abb_capture_pending") or flow.response is None:
            self.handler.responseheaders(flow)
            return
        # mitmproxy forwards headers and data *before* the response hook when
        # streaming. In capture mode alone, defer installing the converter until
        # the entire body is available and the response can still be held.
        flow.response.stream = False

    async def response(self, flow):
        metadata = flow.metadata
        if not metadata.get("abb_capture_pending") or flow.response is None:
            self.handler.response(flow)
            return
        try:
            try:
                self._convert_buffered(flow)
            except Exception:
                self._conversion_error(flow)
                return
            self.handler.response(flow)
            candidate = metadata.pop("abb_capture_candidate", None)
            if candidate is None:
                self._degraded(flow, "response", "candidate_missing")
                return
            if candidate.get("complete"):
                events.emit("client_response_candidate", **candidate)
                await self._wait(flow, "response")
            if metadata.get("abb_capture_pending"):
                events.emit("client_response", **candidate)
        finally:
            metadata.pop("abb_capture_pending", None)
            metadata.pop("abb_capture_candidate", None)

    def _convert_buffered(self, flow):
        response = flow.response
        # Replacement converters can remove the upstream encoding. Preserve a
        # decoder for that case only. Native observe keeps its exact wire bytes.
        encoded = response.copy() if "content-encoding" in response.headers else None
        self.handler.responseheaders(flow)
        stream = response.stream
        if not callable(stream):
            return
        response.stream = False
        content = response.raw_content
        if encoded is not None and "content-encoding" not in response.headers:
            content = encoded.content
        # The original converter and evidence collector own framing, trailers,
        # and EOF processing, even though this flow has coalesced its chunks.
        body = stream(content) if content else b""
        tail = stream(b"")
        response.raw_content = _bytes(body) + _bytes(tail)

    def _conversion_error(self, flow):
        # mitmproxy continues after hook exceptions. Abort failed conversions
        # before any raw upstream bytes escape. Native observation failures
        # must still preserve the original reply.
        native = self.handler.config.mode == "observe"
        if not native and flow.killable:
            flow.kill()
        self._discard_pending(flow)
        capture = flow.metadata.pop("defuzex_capture", None)
        if capture is not None:
            capture.close()
        if native:
            self.handler._capture_error(flow)
        elif not flow.metadata.get("defuzex_stream_failed"):
            self.handler._emit_error(flow, "Buffered response conversion failed",
                                     code=ErrorCode.STREAM_PROCESSING_FAILED)
        client_response.record(self.handler, flow, gap="stream_processing_failed")

    def _discard_pending(self, flow):
        # An interrupted candidate was never forwarded. Let the handler record
        # one incomplete response with the actual cause and no candidate body.
        if flow.metadata.pop("abb_capture_pending", None):
            flow.metadata.pop("abb_capture_candidate", None)
            flow.metadata.pop("abb_client_recorded", None)

    def error(self, flow):
        self._discard_pending(flow)
        self.handler.error(flow)

    async def _wait(self, flow, phase: str):
        # Call IDs come from the interceptor, never from request headers.
        stem = f"{flow.metadata['defuzex_call_id']}.{phase}"
        ready = self.directory / f"{stem}.ready"
        failed = self.directory / f"{stem}.failed"
        try:
            async with asyncio.timeout(self.timeout):
                while flow.metadata.get("abb_capture_pending"):
                    signal = await asyncio.to_thread(_signal, ready, failed)
                    if signal == "ready":
                        return
                    if signal:
                        self._degraded(flow, phase, signal)
                        return
                    await asyncio.sleep(0.05)
        except TimeoutError:
            self._degraded(flow, phase, "timeout")
        except OSError:
            self._degraded(flow, phase, "signal_unavailable")

    def _degraded(self, flow, phase: str, reason: str):
        events.emit("capture_timeout", agent_id=self.handler.config.agent_id,
                    call_id=flow.metadata["defuzex_call_id"], phase=phase, reason=reason)


def _bytes(chunks) -> bytes:
    # mitmproxy stream transformers return bytes or an iterable of bytes.
    return chunks if isinstance(chunks, bytes) else b"".join(chunks)
