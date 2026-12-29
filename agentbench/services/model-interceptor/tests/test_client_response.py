"""Opt-in Agent-facing responses. All requests and replies use in-memory fixtures."""
import gzip
import json
import os
import unittest
from dataclasses import replace
from unittest.mock import patch

from mitmproxy import http
from test_auto_routing import config, flow, grpc_flow
from test_observe_mode import native_config

from defuzex_model_interceptor.config import Credential
from defuzex_model_interceptor.proxy.addon import ModelInterceptorAddon


class ClientResponseTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.enterContext(patch.dict(os.environ, ABB_CLIENT_CAPTURE="1"))
        self.enterContext(patch("defuzex_model_interceptor.observation.events.emit",
                                side_effect=lambda name, **fields: self.events.append((name, fields))))

    def rows(self, name="client_response"):
        return [fields for event, fields in self.events if event == name]

    def one(self):
        client, = self.rows()
        self.assertEqual(client["call_id"], self.call.metadata["defuzex_call_id"])
        self.assertEqual(len(client["chunks"]), len(client["elapsed_ms"]))
        self.assertEqual(sorted(client["elapsed_ms"]), client["elapsed_ms"])
        return client

    def begin(self, *, native=False, gemini=None, ollama=False, request=None):
        settings = native_config() if native else config()
        headers = {"content-type": "application/json"}
        if request is not None:
            self.call = request
        elif native:
            self.call = flow("https://native.example/v1/messages", b'{"model":"test","messages":[]}',
                             {**headers, "x-api-key": "native-secret"})
        elif gemini:
            self.call = flow("https://generativelanguage.googleapis.com/v1beta/models/test:" + gemini,
                             b'{"contents":[{"parts":[{"text":"Hi"}]}]}',
                             {**headers, "x-goog-api-key": "google-run-token"})
        elif ollama:
            local = Credential("local", "network-isolated", "unused", "target-test-secret")
            settings = replace(settings, credentials=settings.credentials + (local,))
            self.call = flow("https://model.example/api/generate", b'{"model":"test","prompt":"Hi"}', headers)
        else:
            self.call = flow("https://api.openai.com/v1/chat/completions", b'{"model":"test","messages":[]}',
                             {**headers, "authorization": "Bearer openai-run-token"})
        self.addon = ModelInterceptorAddon(settings)
        self.addon.request(self.call)
        self.assertIsNone(self.call.response)

    def reply(self, body, *, status=200, media="application/json"):
        self.call.response = http.Response.make(status, body, {"content-type": media})
        self.addon.responseheaders(self.call)
        self.addon.response(self.call)

    def start_stream(self, **headers):
        self.call.response = http.Response.make(200, b"", {"content-type": "text/event-stream", **headers})
        self.addon.responseheaders(self.call)
        return self.call.response.stream

    def abort(self):
        self.call.error = "Client disconnected."
        self.call.killable = False
        self.addon.error(self.call)

    def test_opt_in_only_and_no_tool_or_count_events(self):
        del os.environ["ABB_CLIENT_CAPTURE"]
        self.begin()
        self.reply(b'{"choices":[]}')
        os.environ["ABB_CLIENT_CAPTURE"] = "1"
        self.begin(request=flow("https://search.example/search", b"{}", {"content-type": "application/json"}))
        self.reply(b"{}")
        self.begin(native=True, request=flow("https://native.example/v1/messages/count_tokens", b"{}",
                                             {"content-type": "application/json"}))
        self.reply(b'{"input_tokens":123}')
        self.assertFalse(self.rows())

    def test_unmodified_json_retains_format_and_has_no_trace_limit(self):
        self.begin()
        raw = b'{ "choices": [], "opaque" : "' + b'x' * 20000 + b'\\u0041" }\r\n'
        self.reply(raw)
        client = self.one()
        self.assertTrue(client["complete"])
        self.assertFalse(client["streaming"] or client["redacted"])
        self.assertEqual(client["body"].encode(), raw)
        self.assertEqual(client["client_payload"], json.loads(raw))
        self.assertEqual(self.call.response.content, raw)

    def test_converted_json_is_distinct_from_provider_response(self):
        self.begin(gemini="generateContent")
        source = b'{"choices":[{"message":{"content":"real reply"}}]}'
        self.reply(source)
        client = self.one()
        self.assertEqual(client["body"].encode(), self.call.response.content)
        self.assertEqual(client["client_payload"]["candidates"][0]["content"]["parts"], [{"text": "real reply"}])
        self.assertEqual(self.rows("llm_response")[0]["raw_body"], source.decode())
        self.assertNotIn("choices", client["body"])

    def test_gemini_stream_includes_eof_output_and_suppresses_empty_input_frames(self):
        self.begin(gemini="streamGenerateContent")
        feed = self.start_stream()
        self.assertEqual(feed(b"dat"), [])
        chunks = [feed(b'a: {"choices":[{"delta":{"content":"alpha"}}]}\n\n'), feed(b"data: [DONE]\n\n"), feed(b"")]
        self.addon.response(self.call)
        client = self.one()
        self.assertEqual(chunks[-1], b"]")
        self.assertEqual(client["content_type"], "application/json")
        self.assertEqual(client["chunks"], [len(chunk) for chunk in chunks if chunk])
        self.assertEqual(client["body"].encode(), b"".join(filter(None, chunks)))
        self.assertEqual(client["client_payload"], json.loads(client["body"]))
        self.assertTrue(client["complete"] and client["streaming"])
        self.assertIsNone(self.rows("llm_response")[0]["client_payload"])

    def test_ndjson_has_actual_converted_frames_including_generated_timestamp(self):
        self.begin(ollama=True)
        feed = self.start_stream()
        raw = b'data: {"choices":[{"delta":{"content":"alpha"}}]}\n\ndata: [DONE]\n\n'
        delivered = feed(raw)
        feed(b"")
        client = self.one()
        self.assertEqual(client["content_type"], "application/x-ndjson")
        self.assertEqual(client["body"].encode(), delivered)
        self.assertEqual(client["client_payload"]["events"], [json.loads(row) for row in delivered.splitlines()])
        self.assertTrue(client["client_payload"]["events"][-1]["done"])

    def test_sse_preserves_split_keys_values_and_utf8(self):
        self.begin()
        feed = self.start_stream()
        chunks = [b'data: {"text":"\xc3', b'\xa9 target-test-', b'secret","nested":{"x-api-',
                  b'key":"private-echo"}}\r\n\r\n', b'data: [DONE]\r\n\r\n']
        self.assertEqual([feed(chunk) for chunk in chunks], chunks)
        feed(b"")
        self.addon.response(self.call)
        client = self.one()
        self.assertFalse(client["redacted"])
        self.assertEqual(client["chunks"], list(map(len, chunks)))
        self.assertEqual(client["body"].encode(), b"".join(chunks))
        self.assertEqual(client["client_payload"]["events"], [
            {"text": "\u00e9 target-test-secret", "nested": {"x-api-key": "private-echo"}}])

    def test_native_compression_preserves_decoded_body(self):
        self.begin(native=True)
        feed = self.start_stream(**{"content-encoding": "gzip"})
        data = b'event: message_stop\ndata: {"type":"message_stop","text":"native-secret"}\n\n'
        wire = gzip.compress(data)
        self.assertEqual(feed(wire), wire)
        feed(b"")
        self.addon.response(self.call)
        client = self.one()
        self.assertEqual(client["chunks"], [len(wire)])
        self.assertEqual(client["body_bytes"], len(data))
        self.assertEqual(client["body"].encode(), data)
        self.assertFalse(client["redacted"])
        self.assertTrue(client["complete"])

    def test_native_non_json_http_error_and_local_envelope(self):
        self.begin(native=True)
        self.reply(b"provider rejected native-secret", status=429, media="text/plain")
        client = self.one()
        self.assertEqual(client["status"], 429)
        self.assertEqual(client["body"], "provider rejected native-secret")
        self.events.clear()
        self.begin()
        self.reply(b"<html>provider error</html>", status=503, media="text/html")
        client = self.one()
        self.assertTrue(client["complete"])
        self.assertEqual(client["status"], 503)
        self.assertEqual(client["content_type"], "application/json")
        self.assertEqual(client["body"].encode(), self.call.response.content)
        self.assertEqual(client["client_payload"]["error"]["code"], "upstream_error")

    def test_failed_conversion_does_not_capture_rejected_chunk(self):
        self.begin(gemini="streamGenerateContent?alt=sse")
        feed = self.start_stream()
        sent = feed(b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n')
        with self.assertRaises(ValueError):
            feed(b'data: {"error":"not delivered"}\n\n')
        self.abort()
        self.assertFalse(self.rows("llm_response"))
        client = self.one()
        self.assertEqual(client["gap"], "stream_processing_failed")
        self.assertFalse(client["complete"])
        self.assertEqual(client["body"].encode(), sent)
        self.assertEqual(client["chunks"], [len(sent)])

    def test_disconnect_only_records_the_forwarded_prefix(self):
        for native in (False, True):
            with self.subTest(native=native):
                self.events.clear()
                self.begin(native=native)
                feed = self.start_stream()
                prefix = b'data: {"text":"started"}\n\ndata: {"partial":'
                self.assertEqual(feed(prefix), prefix)
                self.abort()
                self.assertFalse(self.rows("llm_response"))
                client = self.one()
                self.assertFalse(client["complete"])
                self.assertEqual(client["gap"], "transport_error")
                self.assertEqual(client["body"].encode(), prefix)

    def test_transport_error_never_synthesizes_a_response(self):
        self.begin()
        self.abort()
        self.assertIsNone(self.call.response)
        client = self.one()
        self.assertIsNone(client["body"])
        self.assertIsNone(client["status"])
        self.assertFalse(client["complete"])

    def test_binary_is_an_explicit_gap_without_an_encoded_copy(self):
        self.begin(native=True)
        self.reply(b"\x00\xffnative-secret", media="application/octet-stream")
        client = self.one()
        self.assertIsNone(client["body"])
        self.assertNotIn("client_payload", client)
        self.assertFalse(client["complete"])
        self.assertEqual(client["gap"], "unsupported_binary")

    def test_gemini_grpc_uses_decoded_json_and_omits_opaque_bytes(self):
        for method in ("GenerateContent", "StreamGenerateContent"):
            with self.subTest(method=method):
                self.events.clear()
                self.begin(request=grpc_flow(method))
                if method == "GenerateContent":
                    self.reply(b'{"choices":[{"message":{"content":"ok target-test-secret"}}]}')
                else:
                    feed = self.start_stream()
                    feed(b'data: {"choices":[{"delta":{"content":"ok target-test-secret"}}]}\n\ndata: [DONE]\n\n')
                    feed(b"")
                client = self.one()
                self.assertEqual(client["body_representation"], "grpc_json")
                self.assertEqual(client["grpc_status"], "0")
                self.assertEqual(client["client_payload"], json.loads(client["body"]))
                self.assertIn("ok target-test-secret", client["body"])

    def test_examples_in_reply_text_are_kept_verbatim(self):
        self.begin()
        text = ('Authorization: Bearer abc.def\ncookie: a=1; session=abc\n'
                'token: "a\\"b c" end\npassword: "fixture"\nX-Api-Key: target-test-secret')
        body = json.dumps({"choices": [{"message": {"content": text}}]}).encode()
        self.reply(body)
        client = self.one()
        self.assertEqual(client["body"].encode(), body)
        self.assertEqual(client["client_payload"], json.loads(body))

    def test_tool_call_that_names_a_credential_stays_a_tool_call(self):
        self.begin()
        arguments = json.dumps({"code": "def login(user, password=None):\n    token = 0\n    total_token = 1",
                                "max_token": 100}, indent=2)
        body = json.dumps({"choices": [{"message": {"tool_calls": [
            {"id": "c", "function": {"name": "run", "arguments": arguments}}]}}]}).encode()
        self.reply(body)
        client = self.one()
        call, = client["client_payload"]["choices"][0]["message"]["tool_calls"]
        self.assertEqual(call["function"]["arguments"], arguments)
        self.assertEqual(client["body"].encode(), body)
        self.assertFalse(client["redacted"])

    def test_nested_and_encoded_arguments_remain_intact(self):
        self.begin()
        arguments = {"max_token": 100, "total_token": 1, "password": "private-echo",
                     "accessToken": "private-echo", "code": "token = 0", "note": "target-test-secret"}
        self.reply(json.dumps({"input": arguments, "arguments": json.dumps(arguments)}).encode())
        client = self.one()
        self.assertFalse(client["redacted"])
        self.assertEqual(client["client_payload"]["input"], arguments)
        self.assertEqual(client["client_payload"]["arguments"], json.dumps(arguments))
        self.assertEqual(client["body"].encode(), self.call.response.content)
        self.assertEqual(self.rows("llm_response")[0]["payload"]["input"], arguments)

    def test_sse_code_and_partial_arguments_keep_their_original_bytes(self):
        self.begin()
        feed = self.start_stream()
        parts = ['{"max_token":', ' 100, "code":"token = 0; total_token = 1; password=None"}']
        frames = [{"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": text}}]}}]}
                  for text in parts]
        raw = b"".join(b"data: " + json.dumps(f).encode() + b"\r\n\r\n" for f in frames) + b"data: [DONE]\r\n\r\n"
        feed(raw)
        feed(b"")
        client = self.one()
        self.assertEqual(client["body"].encode(), raw)
        self.assertEqual(client["client_payload"]["events"], frames)
        self.assertFalse(client["redacted"])

    def test_gemini_grpc_reply_with_opaque_bytes_keeps_its_readable_part(self):
        import struct
        from google.ai.generativelanguage_v1beta.types import GenerateContentResponse, Part
        from defuzex_model_interceptor.observation.client_response import _describe
        part = {"text": "hello"}
        cases = {"unknown_fields": GenerateContentResponse.serialize(GenerateContentResponse(
            candidates=[{"content": {"parts": [part]}}])) + b"\xa2\x06\x01a"}
        if "thought_signature" in Part.meta.fields:
            cases["thought_signature"] = GenerateContentResponse.serialize(GenerateContentResponse(
                candidates=[{"content": {"parts": [{**part, "thought_signature": b"abc"}]}}]))
        for name, raw in cases.items():
            with self.subTest(omitted=name):
                fields = {"streaming": False, "complete": False}
                response = http.Response.make(200, struct.pack(">BI", 0, len(raw)) + raw,
                                              {"content-type": "application/grpc"})
                _describe(fields, response, {"observe_protocol": "gemini-grpc"})
                self.assertNotIn("gap", fields)
                self.assertTrue(fields["complete"])
                self.assertEqual(fields["omitted_fields"], [name])
                self.assertEqual(fields["client_payload"], {"candidates": [{"content": {"parts": [part]}}]})

    def test_gate_receives_original_candidate(self):
        self.begin()
        self.call.metadata["abb_capture_pending"] = True
        self.reply(b'{"choices":[],"extra":{"password":"hidden"}}')
        self.assertFalse(self.rows())
        client = self.call.metadata["abb_capture_candidate"]
        self.assertTrue(client["buffered"] and client["complete"])
        self.assertFalse(client["redacted"])
        self.assertEqual(client["body"].encode(), self.call.response.content)
        self.assertEqual(client["client_payload"]["extra"], {"password": "hidden"})

    def test_capture_io_failure_cannot_break_the_stream(self):
        self.begin()
        feed = self.start_stream()
        capture = self.call.metadata["abb_client_stream"].capture
        chunk = b'data: {"choices":[]}\n\ndata: [DONE]\n\n'
        with patch.object(capture, "write", side_effect=OSError("disk full")):
            self.assertEqual(feed(chunk), chunk)
            self.assertEqual(feed(b""), b"")
        client = self.one()
        self.assertEqual(client["gap"], "capture_failed")
        self.assertIsNone(client["body"])
        self.assertEqual(client["status"], 200)
        self.assertFalse(client["complete"])
        self.assertEqual(self.rows("llm_response")[0]["raw_body"], chunk.decode())

    def test_abort_keeps_escaped_field_and_prior_frames(self):
        self.begin(native=True)
        feed = self.start_stream()
        raw = b'data: {"type":"message_start"}\n\ndata: {"pass\\u0077ord":"private-echo'
        self.assertEqual(feed(raw), raw)
        self.abort()
        client = self.one()
        self.assertEqual(client["body"].encode(), raw)
        self.assertFalse(client["redacted"])
        self.assertFalse(client["complete"])

    def test_duplicate_keys_are_preserved_in_raw_text(self):
        self.begin(native=True)
        raw = b'{"text":"native-secret","text":"accepted","accessToken":"private-echo"}'
        self.reply(raw)
        client = self.one()
        self.assertFalse(client["redacted"])
        self.assertEqual(client["body"].encode(), raw)
        self.assertEqual(client["client_payload"]["accessToken"], "private-echo")
        self.assertEqual(client["client_payload"]["text"], "accepted")

    def test_failed_grpc_conversion_has_actual_status_trailers_and_no_fake_success(self):
        self.begin(request=grpc_flow("StreamGenerateContent"))
        feed = self.start_stream()
        chunk = feed(b'data: {"choices":[{"delta":{"content":"first"}}]}\n\n')
        self.assertTrue(chunk)
        feed(b"")
        self.addon.response(self.call)
        client = self.one()
        self.assertEqual(client["chunks"], [len(chunk)])
        self.assertEqual(client["gap"], "stream_processing_failed")
        self.assertEqual(client["grpc_status"], "13")
        self.assertIn("first", client["body"])
        self.assertFalse(client["complete"])

    def test_local_unauthorized_request_captures_exact_envelope_once(self):
        self.addon = ModelInterceptorAddon(config())
        self.call = flow("https://api.openai.com/v1/chat/completions", b'{"model":"test","messages":[]}',
                         {"content-type": "application/json", "authorization": "Bearer bad-auth"})
        self.addon.request(self.call)
        self.addon.response(self.call)
        client = self.one()
        self.assertEqual(client["status"], 401)
        self.assertEqual(client["body"].encode(), self.call.response.content)
        self.assertEqual(client["client_payload"]["error"]["code"], "authentication_failed")

    def test_native_early_close_is_complete_only_after_verified_terminal(self):
        self.begin(native=True)
        feed = self.start_stream()
        body = b'data: {"type":"message_stop"}\n\n'
        self.assertEqual(feed(body), body)
        self.abort()
        self.addon.response(self.call)
        self.abort()
        client = self.one()
        self.assertTrue(client["complete"] and client["client_closed_early"])
        self.assertEqual(client["body"].encode(), body)
        self.assertNotIn("gap", client)
        self.assertTrue(self.rows("llm_response")[0]["client_closed_early"])


class ChatErrorRecordTests(unittest.TestCase):
    def test_error_fields_keep_their_text(self):
        from defuzex_model_interceptor.proxy.common import CommonInterceptor
        handler = CommonInterceptor.__new__(CommonInterceptor)
        handler.secrets = ("target-test-secret",)
        value = {"error": "provider rejected target-test-secret", "password": "hunter2"}
        for capture in ("1", "0"):
            with patch.dict(os.environ, ABB_CLIENT_CAPTURE=capture):
                self.assertEqual(handler._payload(value), value)
