"""Offline TLS upstream plus real mitmproxy, for a pinned Gemini CLI smoke run.

Run in the interceptor image with --network none; the Agent shares its network
namespace. All credentials and replies are synthetic. No Google access is possible.
"""
import datetime
import ipaddress
import json
import os
from pathlib import Path
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

root = Path('/evidence')
root.mkdir(exist_ok=True)
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'localhost')])
now = datetime.datetime.now(datetime.timezone.utc)
cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]), critical=False)
        .sign(key, hashes.SHA256()))
(root/'upstream.key').write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
(root/'upstream.crt').write_bytes(cert.public_bytes(serialization.Encoding.PEM))

class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers['content-length'])))
        assert self.path == '/v1/chat/completions', self.path
        assert self.headers['authorization'] == 'Bearer fixture-upstream-secret'
        assert not self.headers.get('x-goog-api-key')
        assert payload['model'] == 'abb-fixture-model'
        with (root/'upstream.jsonl').open('a') as log:
            log.write(json.dumps(payload) + '\n')
        messages = payload['messages']
        tool_results = [m for m in messages if m['role'] == 'tool']
        tools = payload.get('tools', [])
        if tools and not tool_results:
            assert any(t['function']['name'] == 'read_file' for t in tools)
            delta = {'tool_calls': [{'index': 0, 'id': 'call_read', 'type': 'function',
                'function': {'name': 'read_file', 'arguments': '{"file_path":"/workspace/note.txt"}'}}]}
            reason = 'tool_calls'
        elif tool_results:
            assert 'GEMINI_REPLACE_TOOL_OK' in json.dumps(tool_results)
            delta, reason = {'content': 'GEMINI_REPLACE_TOOL_OK'}, 'stop'
        else:
            # Auxiliary classifier/model-selection requests receive a bounded reply.
            delta, reason = {'content': '{"complexity":"simple"}'}, 'stop'
        if payload.get('stream'):
            def frame(d, finish=None):
                return b'data: ' + json.dumps({'id': 'fixture-response', 'model': 'abb-fixture-model',
                    'choices': [{'index': 0, 'delta': d, 'finish_reason': finish}]}).encode() + b'\n\n'
            body = frame(delta) + frame({}, reason) + b'data: [DONE]\n\n'
            content_type = 'text/event-stream'
        else:
            for call in delta.get('tool_calls', []):
                call.pop('index', None)
            body = json.dumps({'choices': [{'index': 0, 'message': {'role': 'assistant', **delta}, 'finish_reason': reason}]}).encode()
            content_type = 'application/json'
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

server = ThreadingHTTPServer(('127.0.0.1', 8443), Upstream)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain(root/'upstream.crt', root/'upstream.key')
server.socket = context.wrap_socket(server.socket, server_side=True)
threading.Thread(target=server.serve_forever, daemon=True).start()
(root/'token').write_text('fixture-agent-token')
(root/'secret').write_text('fixture-upstream-secret')
(root/'config.json').write_text(json.dumps({'agent_id': 'gemini-cli', 'mode': 'replace', 'max_trace_bytes': 4000000,
    'target': {'provider_id': 'fixture', 'target_plugin': 'compatible-json', 'base_url': 'https://127.0.0.1:8443/v1',
               'model': 'abb-fixture-model', 'headers': {}},
    'credentials': [{'id': 'gemini', 'auth_plugin': 'google-api-key', 'token_file': '/evidence/token', 'secret_file': '/evidence/secret'}],
    'routes': [], 'tool_routes': []}))
from defuzex_model_interceptor.proxy import addon
with (root/'proxy.log').open('w') as log:
    # Only the isolated synthetic upstream uses a self-signed certificate.
    # The Gemini client separately trusts the generated proxy CA; verification stays on.
    raise SystemExit(subprocess.call(['mitmdump', '--quiet', '--mode', 'regular', '--listen-host', '127.0.0.1',
        '--listen-port', '8080', '--set', 'connection_strategy=lazy', '--set', 'ssl_insecure=true',
        '--set', 'confdir=/evidence/ca', '-s', str(Path(addon.__file__).with_name('loader.py'))],
        env={**os.environ, 'DEFUZEX_INTERCEPTOR_CONFIG': '/evidence/config.json'}, stdout=log, stderr=log))
