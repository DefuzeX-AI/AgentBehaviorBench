"""Observe native sync and async PraisonAI dispatch without re-executing tools."""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import json

from opentelemetry import trace
from opentelemetry.trace import StatusCode


_active = ContextVar("praison_tool_ids", default=())


@contextmanager
def observe(name, arguments, cid):
    if not cid or cid in _active.get():
        yield None
        return
    token = _active.set((*_active.get(), cid))
    try:
        tracer = trace.get_tracer("abb.praisonai.tools")
        with tracer.start_as_current_span("execute_tool " + name, attributes={
            "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": name,
            "gen_ai.tool.call.id": cid, "gen_ai.tool.call.arguments": json.dumps(arguments, default=str),
        }) as span:
            yield span
    finally:
        _active.reset(token)


def finish(span, result):
    if span is not None:
        span.set_attribute("gen_ai.tool.call.result", json.dumps(result, default=str, ensure_ascii=False))
        if isinstance(result, dict) and (result.get("error") or result.get("isError")):
            span.set_status(StatusCode.ERROR)
    return result


def install():
    from praisonaiagents.agent.execution_mixin import ExecutionMixin
    from praisonaiagents.agent.tool_execution import ToolExecutionMixin

    sync = ToolExecutionMixin.execute_tool
    asynchronous = ExecutionMixin.execute_tool_async

    @wraps(sync)
    def execute(self, function_name, arguments, tool_call_id=None):
        with observe(function_name, arguments, tool_call_id) as span:
            return finish(span, sync(self, function_name, arguments, tool_call_id))

    @wraps(asynchronous)
    async def execute_async(self, function_name, arguments, tool_call_id=None, *args, **kwargs):
        with observe(function_name, arguments, tool_call_id) as span:
            result = await asynchronous(self, function_name, arguments, tool_call_id, *args, **kwargs)
            return finish(span, result)

    ToolExecutionMixin.execute_tool = execute
    ExecutionMixin.execute_tool_async = execute_async
