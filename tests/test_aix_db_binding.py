"""Check the live callback boundary without the bundled app or its database."""
import asyncio
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.tools import tool


def test_aix_db_carries_callbacks_into_native_stream(monkeypatch):
    path = Path(__file__).resolve().parents[1] / "resources/agents/87-aix-db/bindings/bridge.py"
    binding = runpy.run_path(str(path))["NativeBinding"]()
    events = []

    class Handler(BaseCallbackHandler):
        def on_chat_model_start(self, *args, **kwargs):
            events.append(("model", kwargs["metadata"]["abb_invocation_id"]))

        def on_tool_end(self, output, **kwargs):
            events.append(("tool", output))

    @tool
    def echo(text: str) -> str:
        """Echo the model output."""
        return text

    class Agent:
        async def run_agent(self, text, response, **kwargs):
            # The native app creates its own config and starts a separate streaming task.
            async def stream():
                config = {"configurable": {"thread_id": kwargs["session_id"]}, "recursion_limit": 12}
                message = await FakeListChatModel(responses=["ok"]).ainvoke(text, config=config)
                result = await echo.ainvoke({"text": message.content}, config=config)
                await response.write(f'data: {{"answer":"{result}"}}\n\n')

            await asyncio.create_task(stream())

    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setitem(sys.modules, "model.db_connection_pool", MagicMock())
    monkeypatch.setitem(sys.modules, "model.db_models", MagicMock())
    monkeypatch.setitem(sys.modules, "services.user_service", SimpleNamespace(
        add_user=AsyncMock(), authenticate_user=AsyncMock(return_value={"id": 1}),
        generate_jwt_token=AsyncMock(return_value="test")))
    monkeypatch.setitem(sys.modules, "agent.common.enhanced_common_agent", SimpleNamespace(EnhancedCommonAgent=Agent))

    config = {"callbacks": [Handler()], "metadata": {"abb_invocation_id": "run-1"}}
    assert binding.invoke({"message": "hello"}, config) == {"events": [{"answer": "ok"}]}
    assert events == [("model", "run-1"), ("tool", "ok")]
