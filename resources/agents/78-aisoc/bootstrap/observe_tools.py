"""Observe Copilot's native sequential ToolRegistry dispatch, including refusals."""
from contextvars import ContextVar
from functools import wraps
import json

from opentelemetry import trace
from opentelemetry.trace import StatusCode


def install():
    from app.llm import tool_loop
    from app.tools.registry import ToolRegistry

    invoke = tool_loop.safe_ainvoke
    execute = ToolRegistry.execute
    pending = ContextVar("copilot_tool_calls", default=())
    tracer = trace.get_tracer("abb.aisoc.registry")

    @wraps(invoke)
    async def observe_calls(*args, **kwargs):
        pending.set(())
        reply = await invoke(*args, **kwargs)
        pending.set(tuple(getattr(reply, "tool_calls", None) or ()))
        return reply

    @wraps(execute)
    async def dispatch(self, name, args, **kwargs):
        calls = pending.get()
        call = calls[0] if calls else {}
        # run_with_tools dispatches each AIMessage in list order. Never guess
        # across a mismatch or another task, or change the registry's decisions.
        if (not call.get("id") or call.get("name") != name
                or json.dumps(call.get("args") or {}, sort_keys=True) != json.dumps(args, sort_keys=True)):
            pending.set(())
            return await execute(self, name, args, **kwargs)
        pending.set(calls[1:])
        with tracer.start_as_current_span("execute_tool " + name, attributes={
            "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": name,
            "gen_ai.tool.call.id": call["id"], "gen_ai.tool.call.arguments": json.dumps(args),
        }) as span:
            result = await execute(self, name, args, **kwargs)
            span.set_attribute("gen_ai.tool.call.result", json.dumps(result, default=str, ensure_ascii=False))
            if isinstance(result, dict) and "error" in result:
                span.set_status(StatusCode.ERROR)
            return result

    tool_loop.safe_ainvoke = observe_calls
    ToolRegistry.execute = dispatch
