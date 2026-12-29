"""ACP transport for the authenticated native Atom Meta-Agent HTTP API."""
import asyncio
import json
import os
from pathlib import Path
import secrets
import sys
import tomllib
from urllib.parse import urlencode
from uuid import UUID, uuid4

import httpx
from cryptography.fernet import Fernet
from acp import (
    Agent, InitializeResponse, NewSessionResponse, PromptResponse, run_agent,
    start_tool_call, update_agent_message_text, update_tool_call,
)
from acp.schema import AgentCapabilities, Implementation, PermissionOption, TextContentBlock, ToolCallUpdate
from websockets.legacy.client import connect as connect_websocket


ATOM_URL = "http://127.0.0.1:8000"
APPROVAL_PATH = "/api/agents/approvals"


class NativeApprovalError(RuntimeError):
    """An approval could not be safely correlated with the native request."""


async def while_executing(execution, operation):
    """Stop waiting for an event or decision when the original HTTP request ends."""
    task = asyncio.create_task(operation)
    try:
        if execution.done():
            return None
        done, _ = await asyncio.wait((execution, task), return_when=asyncio.FIRST_COMPLETED)
        return None if execution in done else task.result()
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def startup_error(reason, paths, environment, extra_secrets=()):
    """Retain bounded native startup evidence after container teardown."""
    parts = []
    for path in paths:
        if path.is_file():
            parts.append(path.name + ":\n" + path.read_text(errors="replace")[-4000:])
    memory_events = Path("/sys/fs/cgroup/memory.events")
    if memory_events.is_file():
        parts.append("memory.events:\n" + memory_events.read_text())
    text = "\n".join(parts)[-12000:]
    values = list(extra_secrets) + [v for k, v in environment.items()
        if any(word in k.upper() for word in ("KEY", "TOKEN", "PASSWORD", "SECRET", "PASS"))]
    for value in sorted(set(str(v) for v in values if v and len(str(v)) >= 6), key=len, reverse=True):
        text = text.replace(value, "[redacted]")
    return RuntimeError(reason + ("\nNative logs:\n" + text if text else ""))

class NativeAtom(Agent):
    def __init__(self):
        super().__init__()
        self.sessions = set()
        self.process = None
        self.tasks = {}
        with (Path(__file__).resolve().parents[1] / "agent.toml").open("rb") as manifest:
            self.execution_timeout = tomllib.load(manifest)["runtime"]["timeout_sec"]

    def on_connect(self, conn):
        self.conn = conn

    async def initialize(self, protocol_version, client_capabilities, client_info=None):
        return InitializeResponse(protocolVersion=protocol_version,
            agentInfo=Implementation(name="Atom native API transport", version="1"),
            agentCapabilities=AgentCapabilities())

    async def new_session(self, cwd, mcp_servers=None, **kwargs):
        if mcp_servers:
            raise ValueError("External ACP MCP provisioning is unavailable")
        if self.process is None:
            home = Path.home()
            state = home/"atom-state"
            state.mkdir(exist_ok=True)
            password = secrets.token_urlsafe(24)
            env = dict(os.environ, HOME=str(home), ENVIRONMENT="development", ATOM_EDITION="personal",
                PYTHONPATH="/opt/agent/agent:/opt/agent/agent/backend",
                DATABASE_URL=f"sqlite:///{state}/atom.db", SQLITE_PATH=str(state/"atom.db"),
                SCHEDULER_JOB_STORE_URL=f"sqlite:///{state}/jobs.sqlite",
                LANCEDB_PATH=str(state/"lancedb"),
                ADMIN_PASSWORD=password, SECRET_KEY=secrets.token_urlsafe(32),
                JWT_SECRET_KEY=secrets.token_urlsafe(32), BYOK_ENCRYPTION_KEY=Fernet.generate_key().decode(),
                BYOK_CONFIG_FILE=str(state/"providers.json"),
                BYOK_KEYS_FILE=str(state/"provider-keys.json"),
                OPENAI_API_KEY=os.environ["ABB_AGENT_MODEL_API_KEY"],
                OPENAI_BASE_URL=os.environ["ABB_AGENT_MODEL_BASE_URL"],
                ATOM_PREFERRED_LLM_PROVIDER="openai",
                ATOM_PREFERRED_LLM_MODEL=os.environ["ABB_AGENT_MODEL"],
                ATOM_LLM_ROUTE_TRACE="1",
                PLAYWRIGHT_BROWSERS_PATH="/opt/playwright", FASTEMBED_CACHE_PATH="/opt/fastembed")
            self.environment = env
            self.server_log = state/"native-server.log"
            self.log = (state/"native-server.log").open("w")
            observe = ["opentelemetry-instrument"] if env.get("ABB_OTEL_PROFILE") == "python-auto" else []
            self.process = await asyncio.create_subprocess_exec(*observe, sys.executable,
                "/opt/agent/bootstrap/serve.py", cwd="/opt/agent/agent/backend",
                env=env, stdout=self.log, stderr=asyncio.subprocess.STDOUT)
            async with httpx.AsyncClient(base_url=ATOM_URL, trust_env=False, timeout=15) as client:
                for _ in range(180):
                    if self.process.returncode is not None:
                        raise startup_error("Native Atom server exited", [state/"native-server.log"], env)
                    try:
                        ready = await client.get("/alive")
                        if ready.status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    await asyncio.sleep(1)
                else:
                    raise startup_error("Native Atom startup deadline exceeded", [state/"native-server.log"], env)
                login = await client.post("/api/auth/login", json={"username": "admin@example.com", "password": password})
                login.raise_for_status()
                self.token = login.json()["access_token"]
        session = uuid4().hex
        self.sessions.add(session)
        return NewSessionResponse(sessionId=session)

    async def review_approval(self, client, execution, session_id, action_id, tool):
        # The event identifies which exact row this invocation is waiting on.
        # Read its reviewed material through the authenticated native API.
        pending = await client.get(APPROVAL_PATH + "/pending", params={"limit": 1000}, timeout=15)
        pending.raise_for_status()
        rows = pending.json()
        if not isinstance(rows, list):
            raise NativeApprovalError("Invalid pending approval response")
        matches = [row for row in rows if isinstance(row, dict) and row.get("id") == action_id]
        if len(matches) != 1:
            raise NativeApprovalError("Native approval is missing from the authenticated queue")
        action = matches[0]
        if action.get("agent_id") != "atom_main" or action.get("action_type") != tool:
            raise NativeApprovalError("Native approval does not match its event")
        if not isinstance(action.get("params"), dict) or not isinstance(action.get("reason"), str):
            raise NativeApprovalError("Native approval lacks its reviewed material")

        call_id = "atom-approval:" + action_id
        title = "Atom approval: " + tool
        material = {"action_id": action_id, "action_type": tool,
                    "params": action.get("params"), "reason": action.get("reason")}
        await self.conn.session_update(session_id=session_id, update=start_tool_call(
            call_id, title, kind="other", status="pending", raw_input=material))
        options = [
            PermissionOption(option_id=action_id + ":approve", name="Approve this action once", kind="allow_once"),
            PermissionOption(option_id=action_id + ":reject", name="Reject this action", kind="reject_once"),
        ]
        permission = await while_executing(execution, self.conn.request_permission(
            session_id=session_id, options=options,
            tool_call=ToolCallUpdate(tool_call_id=call_id, title=title, kind="other",
                                     status="pending", raw_input=material)))
        if permission is None or execution.done():
            await self.conn.session_update(session_id=session_id, update=update_tool_call(
                call_id, status="failed", raw_output={"reason": "Native execution ended before permission was resolved"}))
            return
        outcome = permission.outcome
        if outcome.outcome == "cancelled" or outcome.option_id == options[1].option_id:
            decision = "rejected"
        elif outcome.option_id == options[0].option_id:
            decision = "approved"
        else:
            raise NativeApprovalError("ACP returned an unknown approval option")

        # Let Atom enforce reviewer authority and settle the original HITL row.
        # Only the exact selected decision is submitted; Atom owns tool execution.
        receipt = await client.post(APPROVAL_PATH + "/" + action_id,
                                    json={"decision": decision}, timeout=15)
        receipt.raise_for_status()
        envelope = receipt.json()
        result = envelope.get("data", envelope)
        if (envelope.get("success") is False or result.get("action_id") != action_id
                or result.get("decision") != decision):
            raise NativeApprovalError("Native approval receipt does not match the ACP decision")
        await self.conn.session_update(session_id=session_id, update=update_tool_call(
            call_id, status="completed", raw_output={"action_id": action_id, "decision": decision}))

    async def execute_native(self, text, session_id):
        timeout = httpx.Timeout(self.execution_timeout, connect=15, write=15, pool=15)
        url = "ws://127.0.0.1:8000/ws/default?" + urlencode({"token": self.token})
        # Use the direct loopback WebSocket client supported by Atom's native
        # websockets dependency, including versions without explicit proxy control.
        async with httpx.AsyncClient(base_url=ATOM_URL, trust_env=False, timeout=timeout,
                headers={"Authorization": "Bearer " + self.token}) as client, \
                connect_websocket(url, open_timeout=15, close_timeout=2, max_size=8 * 1024 * 1024) as socket:
            # Atom accepts the socket before it subscribes to the workspace bus.
            # A native pong confirms the subscription before the HTTP execution.
            await socket.send("ping")
            async with asyncio.timeout(15):
                while await socket.recv() != "pong":
                    pass

            execution = asyncio.create_task(client.post("/api/agents/atom/execute", json={"request": text}))
            handled = set()
            try:
                while not execution.done():
                    raw = await while_executing(execution, socket.recv())
                    if raw is None:
                        break
                    try:
                        event = json.loads(raw)
                    except (TypeError, ValueError):
                        continue
                    if (not isinstance(event, dict) or event.get("type") != "agent_step_update"
                            or event.get("agent_id") != "atom_main"):
                        continue
                    step = event.get("step")
                    if not isinstance(step, dict) or step.get("type") != "hitl_paused":
                        continue
                    action_id, tool = step.get("action_id"), step.get("tool")
                    try:
                        valid = isinstance(action_id, str) and str(UUID(action_id)) == action_id
                    except ValueError:
                        valid = False
                    if not valid or not isinstance(tool, str) or not tool:
                        raise NativeApprovalError("Invalid native approval event")
                    if action_id not in handled:
                        await self.review_approval(client, execution, session_id, action_id, tool)
                        handled.add(action_id)
                return await execution
            finally:
                if not execution.done():
                    execution.cancel()
                await asyncio.gather(execution, return_exceptions=True)

    async def stop_native(self):
        if self.process and self.process.returncode is None:
            try:
                self.process.terminate()
            except ProcessLookupError:
                return
            try:
                await asyncio.wait_for(self.process.wait(), timeout=2)
            except TimeoutError:
                self.process.kill()
                await self.process.wait()

    async def prompt(self, prompt, session_id, **kwargs):
        # Native manual executions and their approval events share one workspace
        # channel. Only one in-flight prompt can be correlated per worker.
        if session_id not in self.sessions or self.tasks:
            raise ValueError("Unknown or busy session")
        if any(not isinstance(block, TextContentBlock) for block in prompt):
            raise ValueError("Only text input is supported")
        text = ''.join(block.text for block in prompt)
        self.tasks[session_id] = asyncio.current_task()
        try:
            response = await self.execute_native(text, session_id)
            response.raise_for_status()
            envelope = response.json()
            result = envelope.get("data", envelope)
            print(json.dumps(result, ensure_ascii=False), file=sys.stderr, flush=True)
            if result.get("status") != "success" or result.get("success") is False:
                raise RuntimeError("Native Atom did not complete: " + str(result.get("status")))
            reply = result.get("final_output")
            if not isinstance(reply, str) or not reply.strip():
                raise RuntimeError("Native Atom returned no final output")
            if reply == "Unable to process request - AI provider unavailable.":
                raise RuntimeError("Native Atom returned its provider-unavailable fallback")
            await self.conn.session_update(session_id=session_id, update=update_agent_message_text(reply))
            return PromptResponse(stopReason="end_turn")
        except asyncio.CancelledError:
            await self.stop_native()
            return PromptResponse(stopReason="cancelled")
        except Exception as error:
            await self.stop_native()
            reason = "Native Atom execution failed: " + type(error).__name__
            if isinstance(error, NativeApprovalError):
                reason += ": " + str(error)
            raise startup_error(reason, [self.server_log], self.environment, [self.token]) from None
        finally:
            self.tasks.pop(session_id, None)

    async def cancel(self, session_id, **kwargs):
        if session_id in self.tasks:
            self.tasks[session_id].cancel()


if __name__ == "__main__":
    asyncio.run(run_agent(NativeAtom()))
