"""Exercise the real response recorder and trace emitter without a proxy."""
import io
import json
import os
import time
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

from defuzex_model_interceptor.observation import client_response, events


class StreamResponse:
    status_code = 200
    headers = {"content-type": "text/event-stream"}

    def copy(self):
        return StreamResponse()

    @property
    def content(self):
        return self.raw_content


class CaptureLogTests(unittest.TestCase):
    def capture(self, chunks, *, interrupted=False):
        flow = SimpleNamespace(response=StreamResponse(), metadata={
            "defuzex_call_id": "call", "defuzex_started": time.monotonic()})
        proxy = SimpleNamespace(config=SimpleNamespace(max_trace_bytes=16, agent_id="demo"),
                                secrets=("test-secret",))
        with patch.dict(os.environ, ABB_CLIENT_CAPTURE="1"), redirect_stdout(io.StringIO()) as log:
            forward = client_response.track_stream(proxy, flow, lambda chunk: chunk)
            self.assertEqual([forward(chunk) for chunk in chunks], chunks)
            if interrupted:
                client_response.record(proxy, flow, gap="transport_error")
            else:
                self.assertEqual(forward(b""), b"")
        # An independent log reader can split inside *any* multibyte sequence.
        wire = log.getvalue().encode()
        line = "".join(wire[i:i + 1].decode("utf-8", "replace") for i in range(len(wire)))
        record = json.loads(line.removeprefix(events.TRACE_PREFIX))
        self.assertEqual(record["chunks"], list(map(len, chunks)))
        self.assertEqual(record["body_bytes"], sum(map(len, chunks)))
        return record

    def test_utf8_crosses_stream_and_log_boundaries(self):
        raw = 'data: {"text":"é—测试🛰"}\r\n\r\ndata: [DONE]\r\n\r\n'.encode()
        split = raw.index("—".encode()) + 1
        chunks = [raw[:split], raw[split:split + 1], raw[split + 1:]]
        message = self.capture(chunks)
        self.assertEqual(message["body"].encode(), raw)
        self.assertEqual(message["client_payload"]["events"], [{"text": "é—测试🛰"}])
        self.assertTrue(message["complete"])
        chunks = [raw, b'data: {"text":"test-', b'secret"}\n\n']
        record = self.capture(chunks)
        self.assertEqual(record["body"].encode(), b"".join(chunks))
        self.assertEqual(record["client_payload"]["events"][-1], {"text": "test-secret"})
        self.assertFalse(record["redacted"])

    def test_invalid_bytes_and_partial_terminal_code_point_are_not_fabricated(self):
        for malformed in (b"\xff", b"\xe2\x80"):
            result = self.capture([malformed])
            self.assertFalse(result["complete"])
            self.assertIsNone(result["body"])
            self.assertEqual(result["gap"], "unsupported_binary")
        prefix = b'data: {"text":"ok"}\n\n'
        partial = self.capture([prefix, b"\xe2\x80"], interrupted=True)
        self.assertFalse(partial["complete"])
        self.assertEqual(partial["gap"], "transport_error")
        self.assertEqual(partial["body"].encode(), prefix)

    def test_ordinary_trace_format_unchanged(self):
        with patch.dict(os.environ, ABB_CLIENT_CAPTURE="0"), redirect_stdout(io.StringIO()) as log:
            events.emit("llm_response", text="测试")
        self.assertIn("测试", log.getvalue())
