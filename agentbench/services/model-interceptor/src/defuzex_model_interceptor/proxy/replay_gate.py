"""Local capture mode. A model request never falls through to the network."""
from __future__ import annotations

import asyncio
import json
import time

from mitmproxy import http

from .capture_gate import CaptureGate, _model_request
from ..error import ErrorCode
from ..observation import client_response, events


def _blocked():
    return http.Response.make(409, b'{"error":{"message":"Local replay stopped"}}',
                              {"content-type": "application/json"})


class ReplayGate(CaptureGate):
    """Run normal routing first. On the model path supply only client-side bytes."""

    def _degraded(self, flow, phase, reason):
        super()._degraded(flow, phase, reason)
        raise RuntimeError("Replay checkpoint unavailable")

    async def request(self, flow):
        meta = flow.metadata
        try:
            self.handler.request(flow)
            if flow.response is not None or meta.get("abb_tool") or meta.get("abb_egress"):
                return
            eligible = _model_request(flow)
        except BaseException:
            # Hook exceptions alone do not prevent mitmproxy from forwarding.
            flow.response = _blocked()
            meta["abb_local_replay"] = True
            raise
        meta["abb_local_replay"] = True
        flow.response = _blocked()
        if not eligible:
            self.handler._emit_error(flow, "Unsupported replay operation",
                                     code=ErrorCode.REQUEST_PREPARATION_FAILED, local_status=409)
            return
        meta["abb_capture_pending"] = True
        try:
            await self._wait(flow, "request")
            cid = meta["defuzex_call_id"]
            path = self.directory / f"{cid}.reply.json"
            reply = json.loads(await asyncio.to_thread(path.read_bytes))
            raw = reply["body"].encode("utf-8")
            media = reply["content_type"]
            response = http.Response.make(reply["status"], raw, {"content-type": media})
            # Reuse capture's parser. Only the final buffered
            # body is sent, regardless of how many chunks the archived call had.
            flow.response = response
            try:
                client_response.record(self.handler, flow)
            finally:
                flow.response = _blocked()
            candidate = meta.pop("abb_capture_candidate")
            if not candidate["complete"] or "client_payload" not in candidate:
                raise ValueError("Invalid replay candidate")
            elapsed = round((time.monotonic() - meta["defuzex_started"]) * 1000, 3)
            sse = media.lower().startswith("text/event-stream")
            if sse:
                candidate.update(streaming=True, chunks=[len(raw)], elapsed_ms=[elapsed])
            payload = candidate["client_payload"]
            events.emit("llm_response", **self.handler._fields(flow), model=meta.get("defuzex_target_model"),
                        status=candidate["status"], latency_ms=elapsed, streaming=sse,
                        payload=payload, client_payload=payload, raw_body=candidate["body"],
                        source="local_provider", truncated=False)
            events.emit("client_response_candidate", **candidate)
            await self._wait(flow, "response")
            if not meta.get("abb_capture_pending"):
                raise RuntimeError("Replay client disconnected")
            flow.response = response
            events.emit("client_response", **candidate)
        except Exception:
            flow.response = _blocked()
            self.handler._emit_error(flow, "Local replay unavailable",
                                     code=ErrorCode.REQUEST_PREPARATION_FAILED, local_status=409)
        finally:
            meta.pop("abb_capture_pending", None)
            meta.pop("abb_capture_candidate", None)

    def responseheaders(self, flow):
        if not flow.metadata.get("abb_local_replay"):
            super().responseheaders(flow)

    async def response(self, flow):
        if not flow.metadata.get("abb_local_replay"):
            await super().response(flow)
