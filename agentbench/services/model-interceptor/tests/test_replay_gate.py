import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from defuzex_model_interceptor.observation import events
from defuzex_model_interceptor.proxy.addon import ModelInterceptorAddon
from defuzex_model_interceptor.proxy.replay_gate import ReplayGate
from test_auto_routing import config, flow


class LocalReplayTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.events = []
        self.enterContext(patch.dict(os.environ, ABB_CLIENT_CAPTURE="1"))
        self.enterContext(patch.object(events, "emit", side_effect=lambda name, **data: self.events.append((name, data))))
        self.gate = ReplayGate(ModelInterceptorAddon(config()), self.base, timeout=1)

    def req(self):
        return flow("https://api.openai.com/v1/chat/completions",
                    b'{"model":"test","messages":[{"role":"user","content":"hello"}]}',
                    {"content-type": "application/json", "authorization": "Bearer openai-run-token"})

    async def test_replay_after_both_checkpoints(self):
        for typ, raw in [("application/json", '{"answer":"hello"}'),
                         ("application/json", '{"password":"target-test-secret","token":0}'),
                         ("text/event-stream", 'data: {"choices":[],"message":"测试"}\n\ndata: [DONE]\n\n')]:
            r = self.req()
            task = asyncio.create_task(self.gate.request(r))
            await asyncio.sleep(0)
            self.assertEqual(self.events[-1][0], "llm_request")
            self.assertEqual(r.response.status_code, 409)
            cid = r.metadata["defuzex_call_id"]
            (self.base / (cid + ".reply.json")).write_text(json.dumps(
                {"body": raw, "content_type": typ, "status": 200}), encoding="utf8")
            (self.base / (cid + ".request.ready")).touch()
            for _ in range(60):
                if self.events[-1][0] == "client_response_candidate":
                    break
                await asyncio.sleep(.01)
            self.assertEqual(self.events[-1][0], "client_response_candidate")
            self.assertEqual(self.events[-1][1]["body"], raw)
            self.assertEqual(r.response.status_code, 409)
            (self.base / (cid + ".response.ready")).touch()
            await task
            self.gate.responseheaders(r)
            await self.gate.response(r)
            self.assertEqual(r.response.content, raw.encode())
            self.assertEqual(self.events[-1][1]["body"], raw)
            self.assertEqual([x[0] for x in self.events[-4:]],
                             ["llm_request", "llm_response", "client_response_candidate", "client_response"])

    async def test_no_reply_timeout_blocks_instead_of_forwarding(self):
        self.gate.timeout = .005
        r = self.req()
        await self.gate.request(r)
        self.assertEqual(r.response.status_code, 409)
        self.assertNotIn("client_response", [x[0] for x in self.events])

    async def test_tools_still_execute(self):
        r = flow("https://search.example/search", b"{}", {"content-type": "application/json"})
        await self.gate.request(r)
        self.assertTrue(r.metadata["abb_tool"])
        self.assertIsNone(r.response)
