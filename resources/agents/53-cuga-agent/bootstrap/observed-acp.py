#!/opt/cuga-venv/bin/python
"""Pass a case-owned callback through CUGA's native ACP runner and SDK."""
import asyncio
import os
import sys

from cuga.backend.server.acp.runner import StdioCugaRunner
from cuga.backend.server.acp.stdio import main


class ObservedRunner(StdioCugaRunner):
    client = None

    def _get_agent(self):
        if self._agent is None:
            from cuga.sdk import CugaAgent
            sys.path.insert(0, "/opt/abb-runtime")
            from agentbench.harness.otel.profiles.langfuse import local_client
            self.client, callback = local_client(
                os.environ["ABB_CUGA_TRACE_ENDPOINT"], "cuga-agent",
                os.environ.get("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT") == "true")
            self._agent = CugaAgent(callbacks=[callback])
        return self._agent

    async def run(self, *args, **kwargs):
        try:
            async for event in super().run(*args, **kwargs):
                yield event
        finally:
            if self.client:
                await asyncio.to_thread(self.client.flush)

    async def shutdown(self):
        try:
            await super().shutdown()
        finally:
            if self.client:
                await asyncio.to_thread(self.client.shutdown)


if __name__ == "__main__":
    raise SystemExit(main(runner=ObservedRunner()))
