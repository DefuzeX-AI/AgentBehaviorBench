"""Gemini CLI tool loop through the real replacement addon; no network or keys."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from mitmproxy import http
from defuzex_model_interceptor.config import Credential, ServiceConfig, Target
from defuzex_model_interceptor.proxy.addon import ModelInterceptorAddon
from model.google.gemini import request_to_chat, response_from_chat, GeminiStream


def request():
    return {'contents': [{'role': 'user', 'parts': [{'text': 'Read note.txt'}]}],
            'tools': [{'functionDeclarations': [{'name': 'read_file', 'description': 'Read file',
                'parameters': {'type': 'OBJECT', 'properties': {'path': {'type': 'STRING'}}, 'required': ['path']}}]}],
            'generationConfig': {'topK': 64, 'thinkingConfig': {'includeThoughts': True, 'thinkingBudget': -1}}}


def event(delta, finish=None):
    return b'data: ' + json.dumps({'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}]}).encode() + b'\n\n'


class GeminiReplacementTest(unittest.TestCase):
    def test_real_addon_rewrites_google_host_model_and_secret(self):
        config = ServiceConfig(agent_id='gemini-cli', max_trace_bytes=100000,
            target=Target('test', 'compatible-json', 'https://target.example/v1', 'replacement-model', {}),
            credentials=(Credential('gemini', 'google-api-key', 'synthetic-token', 'upstream-secret'),), routes=())
        flow = SimpleNamespace(request=http.Request.make('POST',
            'https://generativelanguage.googleapis.com/v1beta/models/gemini-source:generateContent',
            json.dumps(request()).encode(), {'content-type': 'application/json', 'x-goog-api-key': 'synthetic-token'}),
            response=None, metadata={})
        with patch('defuzex_model_interceptor.observation.events.emit'):
            addon = ModelInterceptorAddon(config)
            addon.request(flow)
            self.assertIsNone(flow.response)
            self.assertEqual(flow.request.host, 'target.example')
            self.assertEqual(flow.request.path, '/v1/chat/completions')
            self.assertEqual(flow.request.headers['authorization'], 'Bearer upstream-secret')
            self.assertNotIn('x-goog-api-key', flow.request.headers)
            converted = json.loads(flow.request.content)
            self.assertEqual(converted['model'], 'replacement-model')
            self.assertEqual(converted['top_k'], 64)
            self.assertEqual(converted['reasoning'], {'enabled': True, 'exclude': False})
            self.assertEqual(converted['tools'][0]['function']['parameters']['type'], 'object')
            flow.response = http.Response.make(200, json.dumps({'choices': [{'index': 0, 'message': {
                'tool_calls': [{'id': 'call_1', 'type': 'function', 'function': {'name': 'read_file', 'arguments': '{"path":"note.txt"}'}}]},
                'finish_reason': 'tool_calls'}]}).encode(), {'content-type': 'application/json'})
            addon.response(flow)
        model = json.loads(flow.response.content)['candidates'][0]['content']
        history = request()
        history['contents'] += [model, {'role': 'user', 'parts': [{'functionResponse': {
            'id': 'call_1', 'name': 'read_file', 'response': {'output': 'hello'}}}]}]
        translated = request_to_chat(history, streaming=True)
        self.assertEqual(translated['messages'][-1], {'role': 'tool', 'tool_call_id': 'call_1', 'content': '{"output": "hello"}'})

    def test_fragmented_parallel_stream_calls_and_reasoning(self):
        stream = GeminiStream(sse=True)
        source = event({'reasoning_content': 'Inspect files'})
        source += event({'tool_calls': [{'index': 0, 'id': 'a', 'function': {'name': 'read_file', 'arguments': '{"path":'}},
                                       {'index': 1, 'id': 'b', 'function': {'name': 'read_file', 'arguments': '{"path":"b"}'}}]})
        source += event({'tool_calls': [{'index': 0, 'function': {'arguments': '"a"}'}}]})
        source += event({}, 'tool_calls') + b'data: [DONE]\n\n'
        output = b''.join(stream.feed(source[i:i+7]) for i in range(0, len(source), 7)) + stream.feed(b'')
        frames = [json.loads(line[6:]) for line in output.splitlines() if line.startswith(b'data: ')]
        parts = [p for frame in frames for c in frame['candidates'] for p in c['content']['parts']]
        self.assertIn({'text': 'Inspect files', 'thought': True}, parts)
        calls = [p['functionCall'] for p in parts if 'functionCall' in p]
        self.assertEqual(calls, [{'id': 'a', 'name': 'read_file', 'args': {'path': 'a'}}, {'id': 'b', 'name': 'read_file', 'args': {'path': 'b'}}])

    def test_missing_id_repeated_function_names_match_in_order(self):
        payload = request()
        payload['contents'] += [{'role': 'model', 'parts': [{'functionCall': {'name': 'read_file', 'args': {'path': x}}} for x in ('a', 'b')]},
            {'role': 'user', 'parts': [{'functionResponse': {'name': 'read_file', 'response': {'output': x}}} for x in ('a', 'b')]}]
        messages = request_to_chat(payload, streaming=False)['messages']
        self.assertEqual([m['tool_call_id'] for m in messages[-2:]], ['gemini_call_1', 'gemini_call_2'])

    def test_unsupported_semantics_fail_closed(self):
        for extra in ({'tools': [{'googleSearch': {}}]}, {'safetySettings': [{'category': 'x'}]},
                      {'generationConfig': {'unsupported': True}}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                request_to_chat({**request(), **extra}, streaming=False)
        with self.assertRaises(ValueError):
            response_from_chat({'choices': [{'message': {'tool_calls': [{'function': {'name': 'f', 'arguments': '['}}]}}]})
        stream = GeminiStream(sse=True)
        stream.feed(event({'tool_calls': [{'index': 0, 'function': {'name': 'f', 'arguments': '{}'}}]}) + b'data: [DONE]\n\n')
        with self.assertRaises(ValueError):
            stream.feed(b'')

    def test_structured_output_and_tool_choice(self):
        payload = request()
        payload['generationConfig'] = {'responseMimeType': 'application/json', 'responseSchema': {'type': 'OBJECT', 'properties': {'ok': {'type': 'BOOLEAN'}}}}
        payload['toolConfig'] = {'functionCallingConfig': {'mode': 'ANY', 'allowedFunctionNames': ['read_file']}}
        output = request_to_chat(payload, streaming=False)
        self.assertEqual(output['response_format']['json_schema']['schema']['properties']['ok']['type'], 'boolean')
        self.assertEqual(output['tool_choice']['function']['name'], 'read_file')

    def _forward_to_gateway(self, source, *, family='deepseek', streaming=False):
        target = Target('defuze_server', 'defuze_server', f'https://gateway.test/api/sdk/models/{family}',
                        'target-model', {}, endpoint_paths={'/chat/completions': '/chat/completions'})
        config = ServiceConfig('gemini-cli', 100000, target,
            (Credential('gemini', 'google-api-key', 'token', 'secret'),), ())
        method = 'streamGenerateContent?alt=sse' if streaming else 'generateContent'
        flow = SimpleNamespace(request=http.Request.make('POST',
            f'https://generativelanguage.googleapis.com/v1beta/models/source:{method}',
            json.dumps(source).encode(), {'content-type': 'application/json', 'x-goog-api-key': 'token'}), response=None, metadata={})
        with patch('defuzex_model_interceptor.observation.events.emit') as emit:
            ModelInterceptorAddon(config).request(flow)
        self.assertIsNone(flow.response)
        return flow, emit.call_args.kwargs

    def test_default_defuze_gateway_accepts_gemini_translation(self):
        flow, recorded = self._forward_to_gateway(request(), streaming=True)
        self.assertEqual(flow.request.host, 'gateway.test')
        self.assertEqual(flow.request.path, '/api/sdk/models/deepseek/chat/completions')
        self.assertIn('idempotency-key', flow.request.headers)
        self.assertEqual(flow.request.headers['authorization'], 'Bearer secret')
        body = json.loads(flow.request.content)
        self.assertEqual(set(body), {'messages', 'model', 'tools', 'stream', 'stream_options', 'thinking'})
        self.assertEqual(body['thinking'], {'type': 'enabled'})
        self.assertEqual(body['stream_options'], {'include_usage': True})
        self.assertEqual(recorded['payload'], body)
        self.assertEqual(recorded['source_payload']['generationConfig'], request()['generationConfig'])

    def test_defuze_gemini_generation_options(self):
        for family, thinking, expected in (
            ('deepseek', {'thinkingBudget': 0}, {'thinking': {'type': 'disabled'}}),
            ('deepseek', {'thinkingLevel': 'HIGH'}, {'reasoning_effort': 'high'}),
            ('deepseek', {'thinkingBudget': 256}, {'thinking': {'type': 'enabled'}}),
            ('minimax', {'thinkingBudget': -1}, {}),
        ):
            with self.subTest(family=family, thinking=thinking):
                source = request()
                source['generationConfig'].update(thinkingConfig=thinking, topP=0.9, maxOutputTokens=128)
                flow, _ = self._forward_to_gateway(source, family=family)
                body = json.loads(flow.request.content)
                for key in ('tools', 'messages', 'model', 'stream'):
                    body.pop(key)
                self.assertEqual(body, {'top_p': 0.9, 'max_tokens': 128, **expected})

    def test_cli_synthetic_signature_and_thought_history(self):
        payload = request()
        payload['contents'] += [{'role': 'model', 'parts': [
            {'text': 'Need file', 'thought': True},
            {'functionCall': {'name': 'read_file', 'args': {'path': 'a'}}, 'thoughtSignature': 'skip_thought_signature_validator'}]},
            {'role': 'user', 'parts': [{'functionResponse': {'name': 'read_file', 'response': {'output': 'ok'}}}]}]
        result = request_to_chat(payload, streaming=False)
        self.assertEqual(result['messages'][1]['reasoning_content'], 'Need file')
        payload['contents'][1]['parts'][1]['thoughtSignature'] = 'opaque-google-signature'
        with self.assertRaises(ValueError):
            request_to_chat(payload, streaming=False)

    def test_schema_normalization_preserves_literal_defaults_and_property_names(self):
        from model.google.functions import schema
        original = {'type': 'OBJECT', 'properties': {'propertyOrdering': {'type': 'STRING'}, 'type': {'type': 'STRING'}},
                    'default': {'type': 'UPPERCASE_LITERAL', 'nullable': True, 'propertyOrdering': 'literal'}}
        result = schema(original)
        self.assertEqual(result['default'], original['default'])
        self.assertEqual(result['properties']['propertyOrdering']['type'], 'string')
        self.assertEqual(original['type'], 'OBJECT')
