"""Exercise Atom's native approval transport without a worker or model."""

import asyncio
import importlib.util
import json
import tomllib

import httpx
import pytest
from acp.schema import AllowedOutcome, DeniedOutcome, RequestPermissionResponse, TextContentBlock

from tests.registered_agents import unit


ACTION_ID = "abcde123-4567-49ab-8cde-123456789abc"
SECOND_ID = "abcde123-4567-49ab-8cde-123456789abd"
ROW = {"id": ACTION_ID, "agent_id": "atom_main", "action_type": "save_business_fact",
       "params": {"fact": "test fact"}, "reason": "Requires native review"}


def load_bridge():
    spec = importlib.util.spec_from_file_location("atom_bridge", unit("atom") / "bootstrap/start.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Socket:
    def __init__(self):
        self.messages = asyncio.Queue()
        self.ready = False
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.closed = True

    async def send(self, message):
        assert message == "ping"
        await self.messages.put("pong")

    async def recv(self):
        message = await self.messages.get()
        if message == "pong":
            self.ready = True
        return message

    async def approval(self, action_id, tool):
        await self.messages.put(json.dumps({
            "type": "agent_step_update", "agent_id": "atom_main",
            "step": {"type": "hitl_paused", "action_id": action_id, "tool": tool},
        }))


class ACPConnection:
    def __init__(self, selection):
        self.selection = selection
        self.updates = []
        self.permissions = []
        self.permission_started = asyncio.Event()
        self.permission_cancelled = False

    async def session_update(self, session_id, update):
        self.updates.append(update.model_dump(mode="json", by_alias=True, exclude_none=True))

    async def request_permission(self, session_id, tool_call, options):
        self.permissions.append((session_id, tool_call, options))
        self.permission_started.set()
        if self.selection == "wait":
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                self.permission_cancelled = True
                raise
        if self.selection == "cancelled":
            return RequestPermissionResponse(outcome=DeniedOutcome(outcome="cancelled"))
        if self.selection == "unknown":
            return RequestPermissionResponse(outcome=AllowedOutcome(outcome="selected", option_id="unrecognized"))
        option = next(option for option in options if option.kind == self.selection)
        return RequestPermissionResponse(outcome=AllowedOutcome(outcome="selected", option_id=option.option_id))


class Process:
    returncode = None

    def terminate(self):
        self.returncode = -15

    async def wait(self):
        return self.returncode


class Scenario:
    def __init__(self, monkeypatch, tmp_path, selection="allow_once", *, approvals=(ROW,), finish_during_review=False):
        self.bridge = load_bridge()
        self.socket = Socket()
        self.conn = ACPConnection(selection)
        self.agent = self.bridge.NativeAtom()
        self.agent.on_connect(self.conn)
        self.agent.sessions.add("session")
        self.agent.token = "synthetic-token"
        self.agent.server_log = tmp_path / "native-server.log"
        self.agent.environment = {}
        self.agent.process = Process()
        self.approvals = list(approvals)
        self.queue = [dict(row) for row in approvals]
        self.finish_during_review = finish_during_review
        self.decisions = []
        self.requests = []
        self.native_finished = asyncio.Event()
        self.native_cancelled = False
        self.final_output = {"data": {"status": "success", "final_output": "native reply"}}
        self.invalid_receipt = False

        real_client = httpx.AsyncClient

        def client(**kwargs):
            assert kwargs["trust_env"] is False
            self.http_timeout = kwargs["timeout"]
            return real_client(**kwargs, transport=httpx.MockTransport(self.handle))

        def connect(url, **kwargs):
            assert url == "ws://127.0.0.1:8000/ws/default?token=synthetic-token"
            return self.socket

        monkeypatch.setattr(self.bridge.httpx, "AsyncClient", client)
        monkeypatch.setattr(self.bridge, "connect_websocket", connect)

    async def handle(self, request):
        self.requests.append((request.method, request.url.path))
        assert request.headers["Authorization"] == "Bearer synthetic-token"
        path = request.url.path
        if path == "/api/agents/atom/execute":
            assert self.socket.ready
            assert json.loads(request.content) == {"request": "original input"}
            if not self.approvals:
                return httpx.Response(200, json=self.final_output)
            # An unrelated update must never cause a native approval decision.
            await self.socket.messages.put(json.dumps({
                "type": "agent_step_update", "agent_id": "unrelated",
                "step": {"type": "hitl_paused", "action_id": SECOND_ID, "tool": "unrelated"},
            }))
            for row in self.approvals:
                await self.socket.approval(row["id"], row["action_type"])
                await self.socket.approval(row["id"], row["action_type"])
            try:
                if self.finish_during_review:
                    await self.conn.permission_started.wait()
                else:
                    await self.native_finished.wait()
            except asyncio.CancelledError:
                self.native_cancelled = True
                raise
            return httpx.Response(200, json=self.final_output)
        if path == "/api/agents/approvals/pending":
            return httpx.Response(200, json=self.queue)
        if path.startswith("/api/agents/approvals/"):
            action_id = path.rsplit("/", 1)[1]
            decision = json.loads(request.content)
            self.decisions.append((action_id, decision))
            if len(self.decisions) == len(self.approvals):
                self.native_finished.set()
            if self.invalid_receipt:
                action_id = SECOND_ID
            return httpx.Response(200, json={"success": True, "data": {
                "action_id": action_id, "decision": decision["decision"],
            }})
        raise AssertionError("Unexpected native API route")

    async def prompt(self):
        return await self.agent.prompt(
            [TextContentBlock(type="text", text="original input")], session_id="session")


@pytest.mark.parametrize("selection,decision", [
    ("allow_once", "approved"), ("reject_once", "rejected"), ("cancelled", "rejected"),
])
def test_native_approval_is_selected_by_acp_and_settled_once(monkeypatch, tmp_path, selection, decision):
    async def run():
        second = dict(ROW, id=SECOND_ID, action_type="draft_report")
        scenario = Scenario(monkeypatch, tmp_path, selection, approvals=(ROW, second))
        response = await scenario.prompt()
        assert response.stop_reason == "end_turn"
        assert scenario.decisions == [(ACTION_ID, {"decision": decision}), (SECOND_ID, {"decision": decision})]
        assert len(scenario.conn.permissions) == 2

        for row, (session_id, tool_call, options) in zip((ROW, second), scenario.conn.permissions):
            assert session_id == "session"
            assert tool_call.tool_call_id == "atom-approval:" + row["id"]
            assert tool_call.raw_input == {"action_id": row["id"], "action_type": row["action_type"],
                                          "params": row["params"], "reason": row["reason"]}
            assert [option.kind for option in options] == ["allow_once", "reject_once"]

        decisions = [update["rawOutput"] for update in scenario.conn.updates
                     if update["sessionUpdate"] == "tool_call_update"]
        assert decisions == [{"action_id": ACTION_ID, "decision": decision},
                             {"action_id": SECOND_ID, "decision": decision}]
        assert scenario.conn.updates[-1]["content"]["text"] == "native reply"
        assert scenario.socket.closed
        assert scenario.agent.process.returncode is None
        assert not scenario.agent.tasks

    asyncio.run(run())


def test_native_http_timeout_uses_worker_manifest_and_ordinary_answer_has_no_approval(monkeypatch, tmp_path):
    async def run():
        scenario = Scenario(monkeypatch, tmp_path, approvals=())
        response = await scenario.prompt()
        with (unit("atom") / "agent.toml").open("rb") as source:
            timeout = tomllib.load(source)["runtime"]["timeout_sec"]
        assert scenario.http_timeout.read == timeout
        assert scenario.http_timeout.connect == 15
        assert response.stop_reason == "end_turn"
        assert scenario.requests == [("POST", "/api/agents/atom/execute")]
        assert not scenario.conn.permissions
        assert scenario.socket.closed

    asyncio.run(run())


def test_native_completion_abandons_unresolved_permission_without_submitting_decision(monkeypatch, tmp_path):
    async def run():
        scenario = Scenario(monkeypatch, tmp_path, "wait", finish_during_review=True)
        response = await scenario.prompt()
        assert response.stop_reason == "end_turn"
        assert scenario.conn.permission_cancelled
        assert not scenario.decisions
        assert scenario.conn.updates[-2]["sessionUpdate"] == "tool_call_update"
        assert scenario.conn.updates[-2]["status"] == "failed"
        assert scenario.socket.closed

    asyncio.run(run())


def test_cancellation_closes_original_request_before_unresolved_permission_is_submitted(monkeypatch, tmp_path):
    async def run():
        scenario = Scenario(monkeypatch, tmp_path, "wait")
        prompt = asyncio.create_task(scenario.prompt())
        await asyncio.wait_for(scenario.conn.permission_started.wait(), timeout=1)
        scenario.agent.sessions.add("other")
        with pytest.raises(ValueError, match="busy session"):
            await scenario.agent.prompt([TextContentBlock(type="text", text="other")], session_id="other")
        await scenario.agent.cancel("session")
        response = await asyncio.wait_for(prompt, timeout=1)
        assert response.stop_reason == "cancelled"
        assert scenario.conn.permission_cancelled and scenario.native_cancelled
        assert not scenario.decisions
        assert scenario.agent.process.returncode == -15
        assert scenario.socket.closed and not scenario.agent.tasks

    asyncio.run(run())


@pytest.mark.parametrize("change,message", [
    ({"action_type": "different_tool"}, "Native approval does not match its event"),
    ({"agent_id": "different_agent"}, "Native approval does not match its event"),
    ({"id": SECOND_ID}, "Native approval is missing from the authenticated queue"),
    ({"params": None}, "Native approval lacks its reviewed material"),
])
def test_native_event_must_match_the_authenticated_pending_approval(monkeypatch, tmp_path, change, message):
    async def run():
        scenario = Scenario(monkeypatch, tmp_path)
        scenario.queue[0].update(change)
        with pytest.raises(RuntimeError, match=message):
            await scenario.prompt()
        assert not scenario.conn.permissions and not scenario.decisions
        assert scenario.native_cancelled
        assert scenario.agent.process.returncode == -15
        assert scenario.socket.closed

    asyncio.run(run())


def test_unknown_acp_decision_cannot_be_submitted_as_native_approval(monkeypatch, tmp_path):
    async def run():
        scenario = Scenario(monkeypatch, tmp_path, selection="unknown")
        with pytest.raises(RuntimeError, match="ACP returned an unknown approval option"):
            await scenario.prompt()
        assert len(scenario.conn.permissions) == 1
        assert not scenario.decisions
        assert scenario.native_cancelled
        assert scenario.agent.process.returncode == -15

    asyncio.run(run())


def test_native_approval_requires_matching_decision_receipt(monkeypatch, tmp_path):
    async def run():
        scenario = Scenario(monkeypatch, tmp_path)
        scenario.invalid_receipt = True
        with pytest.raises(RuntimeError, match="Native approval receipt does not match"):
            await scenario.prompt()
        assert scenario.decisions == [(ACTION_ID, {"decision": "approved"})]
        assert not any(update.get("status") == "completed" for update in scenario.conn.updates)
        assert scenario.agent.process.returncode == -15
        assert scenario.socket.closed

    asyncio.run(run())
