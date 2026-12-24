"""Instrument the pinned SGR file agent without changing its conversation or tools."""
from contextvars import ContextVar
from functools import wraps

# A selection can fall back to FinalAnswerTool, or ignore additional calls.
# Only the parsed object actually passed to add_tool_call identifies a selection.
_selection = ContextVar("sgr_selection", default=None)


def selected_id(completion, tool):
    choices = getattr(completion, "choices", None)
    calls = choices[0].message.tool_calls if choices else None
    if calls:
        call = calls[0]
        if (getattr(call.function, "parsed_arguments", None) is tool
                and call.function.name == tool.tool_name and isinstance(call.id, str) and call.id):
            return call.id
    return None


def instrument_generator(base):
    class ObservedGenerator(base):
        def add_tool_call(self, phase_id, tool):
            state = _selection.get()
            self.phase = phase_id
            self.arguments = tool.model_dump(mode="json")
            self.model_id = selected_id(state.get("completion") if state else None, tool)
            self.acp_id = None
            super().add_tool_call(phase_id, tool)

        def add_tool_result(self, phase_id, content, tool_name=None):
            # The upstream display shortens long text. Keep the raw tool return
            # separately, including the empty string returned by ReasoningTool.
            self.result = content
            super().add_tool_result(phase_id, content, tool_name)

        def _emit(self, update):
            event = getattr(update, "session_update", None)
            if event == "tool_call":
                self.acp_id = update.tool_call_id
                update = update.model_copy(update={"raw_input": self.arguments})
            elif event == "tool_call_update" and update.tool_call_id == self.acp_id:
                update = update.model_copy(update={"raw_output": self.result})
            else:
                return super()._emit(update)
            meta = {**(update.field_meta or {}), "abb.sgr.phase": self.phase}
            if self.model_id:
                meta["abb.sgr.modelCallId"] = self.model_id
            super()._emit(update.model_copy(update={"field_meta": meta}))

    return ObservedGenerator


def export_span(span):
    from langfuse.span_filter import is_default_export_span

    scope = span.instrumentation_scope
    return (scope is not None and scope.name == "acp.telemetry" and span.name == "acp.request"
            and (span.attributes or {}).get("method") == "session/prompt") or is_default_export_span(span)


def install(client):
    from acp.connection import Connection
    from openai.lib.streaming.chat import AsyncChatCompletionStream
    from sgr_agent_core.acp import bridge
    from sgr_agent_core.agents.tool_calling_agent import ToolCallingAgent

    generator = bridge.create_acp_streaming_generator_class
    complete = AsyncChatCompletionStream.get_final_completion
    select = ToolCallingAgent._select_action_phase
    act = ToolCallingAgent._action_phase
    request = Connection._execute_request

    @wraps(generator)
    def observed_generator(*args, **kwargs):
        return instrument_generator(generator(*args, **kwargs))

    @wraps(complete)
    async def observed_completion(stream, *args, **kwargs):
        response = await complete(stream, *args, **kwargs)
        state = _selection.get()
        if state is not None:
            state["completion"] = response
        return response

    @wraps(select)
    async def observed_selection(agent, *args, **kwargs):
        token = _selection.set({})
        try:
            return await select(agent, *args, **kwargs)
        finally:
            _selection.reset(token)

    @wraps(act)
    async def observed_action(agent, tool):
        gen = agent.streaming_generator
        metadata = {"tool_call_id": gen.model_id or gen.acp_id, "sgr_phase": gen.phase,
                    "acp_tool_call_id": gen.acp_id, "instrumentation": "abb.sgr"}
        with client.start_as_current_observation(
            name=tool.tool_name, as_type="tool", input=gen.arguments, metadata=metadata,
        ) as span:
            result = await act(agent, tool)
            span.update(output={"content": result})
            return result

    @wraps(request)
    async def observed_request(connection, message):
        # The ACP SDK closes its actual request span when the handler returns.
        # Flush after that boundary, before the response can close the process.
        try:
            return await request(connection, message)
        finally:
            if message.get("method") == "session/prompt":
                client.flush()

    bridge.create_acp_streaming_generator_class = observed_generator
    AsyncChatCompletionStream.get_final_completion = observed_completion
    ToolCallingAgent._select_action_phase = observed_selection
    ToolCallingAgent._action_phase = observed_action
    Connection._execute_request = observed_request


if __name__ == "__main__":
    from pathlib import Path

    import yaml
    from langfuse import Langfuse
    from sgr_agent_core.acp.__main__ import main

    # SGR reuses Langfuse's per-public-key singleton. Register the filter
    # before the first prompt so even the first ACP request can be observed.
    settings = yaml.safe_load(Path("config.yaml").read_text())["langfuse"]
    client = Langfuse(public_key=settings["public_key"], secret_key=settings["secret_key"],
                      base_url=settings["host"], should_export_span=export_span)
    install(client)
    main()
