"""Attach the local callback to the real Django request that runs the graph."""
import asyncio
import os

from agentbench.harness.otel.profiles.langfuse import local_client
from langchain_core.runnables.config import set_config_context
from wharttest_django.asgi import application as django_application


client, callback = local_client(os.environ["ABB_WHARTTEST_TRACE_ENDPOINT"], "wharttest",
                                os.environ.get("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT") == "true")


async def application(scope, receive, send):
    if scope["type"] != "http" or scope.get("path") != "/api/orchestrator/agent-loop/":
        return await django_application(scope, receive, send)
    headers = dict(scope["headers"])
    metadata = {}
    for key in ("abb_input_id", "abb_invocation_id", "abb_run_id"):
        value = headers.get(("x-" + key.replace("_", "-")).encode())
        if value:
            metadata[key] = value.decode("ascii")

    async def send_with_flush(event):
        if event["type"] == "http.response.body" and not event.get("more_body"):
            await asyncio.to_thread(client.flush)
        await send(event)

    with set_config_context({"callbacks": [callback], "metadata": metadata}) as context:
        await context.run(asyncio.create_task, django_application(scope, receive, send_with_flush))
