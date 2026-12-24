"""Verify callback inheritance across the opaque NVIDIA WorkflowRunner boundary."""
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.runnables import RunnableLambda
from langchain_core.tools import tool


def test_native_tool_inherits_callbacks_and_checkpoint(monkeypatch):
    unit = Path(__file__).resolve().parents[1] / "resources/agents/95-deep-researcher-agent"
    bridge = runpy.run_path(str(unit / "bindings/bridge.py"))["create_graph"]()
    chains = {}
    tools = []
    checkpoint_ids = []

    class Handler(BaseCallbackHandler):
        def on_chain_start(self, *args, name, run_id, parent_run_id, **kwargs):
            chains[name] = (run_id, parent_run_id)

        def on_tool_start(self, *args, parent_run_id, metadata, **kwargs):
            tools.append((parent_run_id, metadata["abb_invocation_id"]))

    @tool
    def echo(query: str) -> str:
        """Echo the query."""
        return query

    async def run_query(query, *, conversation_id):
        checkpoint_ids.append(conversation_id)

        async def graph(text, config):
            assert config["configurable"]["thread_id"] == conversation_id
            return await echo.ainvoke({"query": text})

        text = await RunnableLambda(graph, name="graph").ainvoke(
            query, config={"configurable": {"thread_id": conversation_id}}
        )
        return SimpleNamespace(status="success", model_dump=lambda mode: {"status": "success", "result": text})

    runner = SimpleNamespace(start=AsyncMock(), stop=AsyncMock(), run_query=run_query)
    monkeypatch.setenv("DEEP_RESEARCHER_MCP_CONFIG", "test.yml")
    monkeypatch.setitem(sys.modules, "deep_researcher_mcp.workflow_runner",
                        SimpleNamespace(WorkflowRunner=lambda path: runner))
    result = bridge.invoke("hello", {"callbacks": [Handler()], "metadata": {"abb_invocation_id": "inv-1"},
                                     "configurable": {"thread_id": "outer"}})
    assert result == {"status": "success", "result": "hello"}
    assert chains["graph"][1] == chains["WorkflowRunner.run_query"][0]
    assert checkpoint_ids[0] != "outer"
    assert tools == [(chains["graph"][0], "inv-1")]
    runner.stop.assert_awaited_once()
