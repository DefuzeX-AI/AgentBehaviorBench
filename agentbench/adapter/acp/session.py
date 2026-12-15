"""One ACP connection and native Agent session for a single Case attempt."""
import asyncio
import codecs
import os
from acp import PROTOCOL_VERSION, connect_to_agent, text_block
from acp.schema import ClientCapabilities, FileSystemCapabilities, Implementation
from .client import ACPClient, plain
from .errors import ACPError, AgentAborted
from .process import child_environment, terminate_group
from agentbench.observe.acp_evidence import terminal_capabilities


class ACPSession:
    def __init__(self, config, *, trace_environment=None):
        self.trace_environment = trace_environment or {}
        self.config = config
        self.process = self.conn = self.drain_task = None
        self.client = ACPClient(config, self.emit)
        self.callbacks = []
        self.busy = self.closed = False
        self.info = {}
        self._close_lock = asyncio.Lock()
        self.native_calls = set()
        self.evidence_reader = None

    def emit(self, name, data):
        for callback in self.callbacks:
            callback.on_acp_event(name, data)

    async def start(self):
        from .evidence import load_reader
        self.evidence_reader = load_reader(self.config)
        command = self.config.command
        if self.trace_environment.get("ABB_OTEL_PROFILE") == "python-auto":
            command = ("opentelemetry-instrument", *command)
        self.process = await asyncio.create_subprocess_exec(
            *command, cwd=self.config.cwd, env=child_environment(self.config, target=self.trace_environment),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, limit=self.config.max_output_bytes,
            start_new_session=os.name == 'posix')
        self.drain_task = asyncio.create_task(self.drain_stderr())
        self.conn = connect_to_agent(self.client, self.process.stdin, self.process.stdout)
        initialized = await self.conn.initialize(
            protocol_version=PROTOCOL_VERSION, client_capabilities=ClientCapabilities(
                fs=FileSystemCapabilities(read_text_file=True, write_text_file=True), terminal=True,
                field_meta=terminal_capabilities()),
            client_info=Implementation(name='agentbench', version='0.1.0'))
        if initialized.protocol_version != PROTOCOL_VERSION:
            raise ACPError('Unsupported ACP protocol version', phase='initialize')
        self.info = {'initialize': plain(initialized), 'pid': self.process.pid}
        self.emit('initialize', self.info)
        if self.config.auth_method:
            advertised = {item.id for item in initialized.auth_methods or []}
            if self.config.auth_method not in advertised:
                raise ACPError('Configured authentication method is not advertised', code='auth_required')
            await self.conn.authenticate(method_id=self.config.auth_method)
        session = await self.conn.new_session(cwd=self.config.cwd, mcp_servers=[])
        await self.client.bind_session(session.session_id)
        if self.trace_environment.get("ABB_OTEL_SESSION_FILE"):
            from pathlib import Path
            Path(self.trace_environment["ABB_OTEL_SESSION_FILE"]).write_text(str(session.session_id), encoding="utf-8")
        self.info['session'] = plain(session)
        self.emit('session', self.info['session'])

    async def drain_stderr(self):
        decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
        written = 0
        while chunk := await self.process.stderr.read(8192):
            if written < self.config.max_output_bytes:
                kept = chunk[:self.config.max_output_bytes - written]
                self.emit('stderr', {'text': decoder.decode(kept)})
            if written <= self.config.max_output_bytes < written + len(chunk):
                self.emit('stderr_truncated', {'limit': self.config.max_output_bytes})
            written += len(chunk)

    async def invoke(self, text, callbacks):
        if self.closed:
            raise ACPError('ACP session is closed', code='session_closed')
        if self.busy:
            raise ACPError('A prompt is already active for this Case', code='concurrent_prompt')
        self.busy = True
        self.callbacks = callbacks
        self.client.parts, self.client.output_bytes, self.client.error = [], 0, None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.config.timeout
        try:
            if self.conn is None:
                await asyncio.wait_for(self.start(), min(self.config.handshake_timeout, self.config.timeout))
            self.emit('prompt_started', {'session_id': self.client.session_id, 'input': text})
            response = await asyncio.wait_for(self.conn.prompt(
                session_id=self.client.session_id, prompt=[text_block(text)]),
                max(0.001, deadline - loop.time()))
            await self.settle_late_updates(deadline)
            if self.client.error:
                raise self.client.error
            if self.drain_task.done() and self.drain_task.exception():
                raise self.drain_task.exception()
            await self.client.terminals.snapshot_all()
            self.read_native_evidence()
            self.emit('prompt_completed', plain(response))
            stop = response.stop_reason
            if stop == 'cancelled':
                raise AgentAborted(raw_output={'partial_text': ''.join(self.client.parts),
                                                 'stop_reason': stop, 'prompt_response': plain(response)})
            if stop not in ('end_turn', 'refusal'):
                raise ACPError(f'ACP stopped before completion: {stop}', code=stop)
            return ''.join(self.client.parts), {**self.info, 'session_id': self.client.session_id,
                    'stop_reason': stop, 'prompt_response': plain(response)}
        except BaseException as exc:
            try:
                try:
                    await self.client.terminals.snapshot_all()
                except BaseException:
                    pass  # A snapshot failure must not replace the native error.
                self.emit('failure', {'type': type(exc).__name__, 'message': str(exc),
                                      'code': getattr(exc, 'code', None)})
            finally:
                await self.close()
            raise
        finally:
            self.callbacks = []
            self.busy = False

    async def settle_late_updates(self, deadline, quiet=0.5, limit=5.0):
        """Keep the current turn open for ACP updates queued behind the prompt response."""
        loop = asyncio.get_running_loop()
        answered = loop.time()
        deadline = min(deadline, answered + limit)
        while self.client.error is None:
            quiet_until = max(answered, self.client.last_update) + quiet
            remaining = min(quiet_until, deadline) - loop.time()
            if remaining <= 0:
                return
            await asyncio.sleep(remaining)

    def read_native_evidence(self):
        if self.evidence_reader is None:
            return
        try:
            calls = self.evidence_reader(self.client.session_id)
            if not isinstance(calls, list) or len(calls) > 10000:
                raise ValueError('Invalid native evidence collection')
            current = 0
            for call in calls:
                key = (call['native_session_id'], call['native_call_id'])
                if key in self.native_calls:
                    continue
                if key[0] != self.client.session_id:
                    raise ValueError('Native evidence belongs to another session')
                self.emit('native_model_call', call)
                self.native_calls.add(key)
                current += 1
            self.emit('native_evidence_status', {'status': 'captured' if current else 'no_new_calls',
                                               'new_calls': current})
        except Exception as exc:
            self.emit('native_evidence_status', {'status': 'failed', 'error_type': type(exc).__name__})

    async def close(self):
        async with self._close_lock:
            if self.closed:
                return
            self.closed = True
            try:
                if self.conn and self.busy and self.client.session_id:
                    try:
                        await asyncio.wait_for(self.conn.cancel(session_id=self.client.session_id),
                                               self.config.cleanup_timeout)
                    except (Exception, asyncio.CancelledError):
                        pass
            finally:
                try:
                    try:
                        await terminate_group(self.process, self.config.cleanup_timeout,
                                              flush_descendants=bool(self.trace_environment))
                    finally:
                        await self.client.terminals.close()
                finally:
                    if self.conn:
                        try:
                            await asyncio.wait_for(self.conn.close(), self.config.cleanup_timeout)
                        except (Exception, asyncio.CancelledError):
                            pass
                    if self.drain_task:
                        self.drain_task.cancel()
                        await asyncio.gather(self.drain_task, return_exceptions=True)
