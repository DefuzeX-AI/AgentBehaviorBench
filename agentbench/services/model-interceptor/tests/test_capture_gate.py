"""Hold only authorized model calls, using the actual mode handlers and no network."""
import asyncio
import gzip
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import Mock, patch

from mitmproxy import http

from defuzex_model_interceptor.config import ServiceConfig
from defuzex_model_interceptor.observation import events
from defuzex_model_interceptor.proxy import addon
from defuzex_model_interceptor.proxy.capture_gate import CaptureGate
from test_auto_routing import config, flow, grpc_flow
from test_observe_mode import native_config


def native(path="/v1/messages"):
    return flow("https://native.example" + path, b'{"model":"test","messages":[]}',
                {"content-type": "application/json", "x-api-key": "test-native-secret"})


class CaptureGateTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.log = []
        self.enterContext(patch.dict(os.environ, ABB_CLIENT_CAPTURE="1",
                                     ABB_CAPTURE_GATE_DIR=str(self.directory)))
        self.enterContext(patch.object(events, "emit", side_effect=lambda event, **data:
                                       self.log.append({"event": event, **data})))
        self.gate = CaptureGate(addon.ModelInterceptorAddon(native_config()), self.directory, timeout=2)

    def signal(self, request, phase, status="ready"):
        call_id = request.metadata["defuzex_call_id"]
        (self.directory / f"{call_id}.{phase}.{status}").touch()

    async def start_call(self, request, status="ready"):
        task = asyncio.create_task(self.gate.request(request))
        await asyncio.sleep(0)
        self.assertEqual(self.log[-1]["event"], "llm_request")
        self.assertFalse(task.done())
        self.signal(request, "request", status)
        await asyncio.wait_for(task, timeout=1)

    def test_loader_requires_opt_in(self):
        loader = Path(addon.__file__).with_name("loader.py")
        with patch.object(ServiceConfig, "load", return_value=native_config()):
            enabled, = runpy.run_path(str(loader))["addons"]
            self.assertIsInstance(enabled, CaptureGate)
            enabled.running()
            self.assertEqual([e["event"] for e in self.log], ["capture_gate_ready", "interceptor_ready"])
            del os.environ["ABB_CAPTURE_GATE_DIR"]
            normal, = runpy.run_path(str(loader))["addons"]
            self.assertNotIsInstance(normal, CaptureGate)
            self.assertFalse(asyncio.iscoroutinefunction(normal.request))

    async def test_requests_and_response_candidates_are_independently_released(self):
        first, second = native(), native()
        waiting = asyncio.create_task(self.gate.request(first))
        await self.start_call(second)
        self.assertFalse(waiting.done())
        self.signal(first, "request")
        await asyncio.wait_for(waiting, timeout=1)
        raw = b'{"content":[{"text":"test-native-secret"}]}'
        second.response = http.Response.make(200, raw, {"content-type": "application/json"})
        self.gate.responseheaders(second)
        delivery = asyncio.create_task(self.gate.response(second))
        await asyncio.sleep(0)
        candidate = self.log[-1]
        self.assertEqual(candidate["event"], "client_response_candidate")
        self.assertEqual(candidate["call_id"], second.metadata["defuzex_call_id"])
        self.assertFalse(delivery.done())
        self.assertNotIn("client_response", [e["event"] for e in self.log])
        self.signal(second, "response")
        await asyncio.wait_for(delivery, timeout=1)
        self.assertEqual(self.log[-1], {**candidate, "event": "client_response"})
        self.assertEqual(second.response.raw_content, raw)
        self.assertEqual(candidate["body"].encode(), raw)
        self.assertEqual(candidate["client_payload"], json.loads(raw))

    async def test_native_compressed_stream_is_buffered_without_reencoding(self):
        request = native()
        await self.start_call(request)
        stream = b'event: message_stop\ndata: {"type":"message_stop"}\n\n'
        wire = gzip.compress(stream)
        request.response = http.Response.make(200, b"", {"content-type": "text/event-stream",
                                                         "content-encoding": "gzip"})
        self.gate.responseheaders(request)
        self.assertIs(request.response.stream, False)
        request.response.raw_content = wire
        headers = list(request.response.headers.items())
        self.signal(request, "response")
        await self.gate.response(request)
        self.assertEqual(request.response.raw_content, wire)
        self.assertEqual(list(request.response.headers.items()), headers)
        self.assertEqual(self.log[-1]["body"], stream.decode())
        self.assertTrue(self.log[-1]["buffered"])
        self.assertTrue(self.log[-1]["streaming"])
        self.assertEqual(self.log[-1]["chunks"], [len(wire)])

    async def test_replacement_uses_original_stream_converter_and_trailers(self):
        self.gate.handler = addon.ModelInterceptorAddon(config())
        request = grpc_flow("StreamGenerateContent")
        await self.start_call(request)
        stream = (b'data: {"choices":[{"index":0,"delta":{"content":"Hello"}}]}\n\n'
                  b'data: [DONE]\n\n')
        request.response = http.Response.make(200, stream, {"content-type": "text/event-stream",
                                                            "content-encoding": "gzip"})
        self.gate.responseheaders(request)
        self.signal(request, "response")
        await self.gate.response(request)
        self.assertEqual(request.response.headers["content-type"], "application/grpc")
        self.assertEqual(request.response.trailers["grpc-status"], "0")
        self.assertNotIn(b"data:", request.response.raw_content)
        self.assertIn(b"Hello", request.response.raw_content)
        self.assertEqual(self.log[-2]["event"], "client_response_candidate")
        self.assertEqual(self.log[-1]["event"], "client_response")
        self.assertEqual(self.log[-1]["body_representation"], "grpc_json")

    async def test_no_wait_on_authentication_failure_tools_or_counting(self):
        self.gate._wait = Mock(side_effect=AssertionError("Unexpected capture checkpoint"))
        count = native("/v1/messages/count_tokens")
        await self.gate.request(count)
        self.assertEqual(self.log[-1]["event"], "model_auxiliary_request")
        self.gate.handler = addon.ModelInterceptorAddon(config())
        tool = flow("https://search.example/search", b"{}", {"content-type": "application/json"})
        await self.gate.request(tool)
        self.assertEqual(self.log[-1]["event"], "tool_request")
        denied = grpc_flow()
        denied.request.headers["x-goog-api-key"] = "wrong-token"
        await self.gate.request(denied)
        self.gate.responseheaders(denied)
        await self.gate.response(denied)
        self.assertIn("authentication_failed", [e.get("error_code") for e in self.log])
        self.assertNotIn("target-test-secret", str(denied.request.headers))
        self.assertNotIn("llm_request", [e["event"] for e in self.log])
        self.gate._wait.assert_not_called()

    async def test_timeout_and_failed_markers_release_with_diagnostics(self):
        request = native()
        await self.start_call(request, "failed")
        self.assertEqual(self.log[-1]["reason"], "host_failed")
        request.response = http.Response.make(429, b"try later", {"content-type": "text/plain"})
        self.gate.responseheaders(request)
        self.gate.timeout = 0.01
        await asyncio.wait_for(self.gate.response(request), timeout=1)
        errors = [(e["phase"], e["reason"]) for e in self.log if e["event"] == "capture_timeout"]
        self.assertEqual(errors, [("request", "host_failed"), ("response", "timeout")])
        self.assertEqual(self.log[-1]["event"], "client_response")
        self.assertEqual(request.response.status_code, 429)
        self.assertEqual(request.response.raw_content, b"try later")

    async def test_transport_error_never_delivers_a_candidate(self):
        request = native()
        await self.start_call(request)
        request.error = "client disconnected"
        request.killable, request.kill = True, Mock()
        self.gate.error(request)
        request.kill.assert_called_once()
        self.assertIsNone(request.response)
        self.assertNotIn("client_response_candidate", [e["event"] for e in self.log])
        self.assertEqual(self.log[-1]["error_code"], "transport_error")

    async def test_malformed_converted_stream_never_exposes_buffered_bytes(self):
        self.gate.handler = addon.ModelInterceptorAddon(config())
        request = flow("https://generativelanguage.googleapis.com/v1beta/models/test:streamGenerateContent",
                       b'{"contents":[{"parts":[{"text":"Hi"}]}]}',
                       {"content-type": "application/json", "x-goog-api-key": "google-run-token"})
        request.killable, request.kill = True, Mock()
        await self.start_call(request)
        # No terminal frame. The converter can produce output before failing at EOF.
        partial = b'data: {"choices":[{"delta":{"content":"unreleased"}}]}\n\n'
        request.response = http.Response.make(200, partial, {"content-type": "text/event-stream"})
        self.gate.responseheaders(request)
        await self.gate.response(request)
        request.kill.assert_called_once()
        self.assertNotIn("client_response_candidate", [e["event"] for e in self.log])
        self.assertEqual(self.log[-1]["event"], "client_response")
        self.assertIsNone(self.log[-1]["body"])
        self.assertEqual(self.log[-1]["gap"], "stream_processing_failed")
        self.assertFalse(self.log[-1]["complete"])

    async def test_disconnect_during_pending_delivery_discards_candidate(self):
        request = native()
        await self.start_call(request)
        request.response = http.Response.make(200, b'{}', {"content-type": "application/json"})
        self.gate.responseheaders(request)
        delivery = asyncio.create_task(self.gate.response(request))
        await asyncio.sleep(0)
        self.assertEqual(self.log[-1]["event"], "client_response_candidate")
        request.error, request.killable = "client disconnected", False
        self.gate.error(request)
        await asyncio.wait_for(delivery, timeout=1)
        client, = [e for e in self.log if e["event"] == "client_response"]
        self.assertEqual(client["gap"], "transport_error")
        self.assertFalse(client["complete"])
        self.assertIsNone(client["body"])
