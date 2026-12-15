"""Invoke the native NAT-owned LangGraph through its public WorkflowRunner."""
import asyncio
import os
import uuid


class DeepResearcherBridge:
    def __init__(self):
        self._closed = False

    def invoke(self, value, config=None):
        return asyncio.run(self.ainvoke(value, config=config))

    async def ainvoke(self, value, config=None):
        if self._closed:
            raise RuntimeError("DeepResearcherBridge is closed")
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Expected a nonempty text query")
        from deep_researcher_mcp.workflow_runner import WorkflowRunner
        from langchain_core.runnables import RunnableLambda

        runner = WorkflowRunner(os.environ["DEEP_RESEARCHER_MCP_CONFIG"])

        async def run_query(query):
            outcome = await runner.run_query(query, conversation_id=str(uuid.uuid4()))
            if outcome.status != "success":
                raise RuntimeError(outcome.error)
            return outcome.model_dump(mode="json")

        try:
            await runner.start()
            # Propagate observation to nested LangChain calls. NVIDIA owns thread_id.
            observation = {k: v for k, v in (config or {}).items() if k in ("callbacks", "tags", "metadata")}
            return await RunnableLambda(run_query, name="WorkflowRunner.run_query").ainvoke(value, config=observation)
        finally:
            await runner.stop()

    def close(self):
        self._closed = True

    async def aclose(self):
        self.close()


def create_graph():
    return DeepResearcherBridge()
