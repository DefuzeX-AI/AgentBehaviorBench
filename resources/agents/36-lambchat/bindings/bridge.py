"""ABB runs LambChat's native Quick graph and follows its Search handoff.

The worker has one isolated Case. Quick and the inner Search graph must use
the same checkpoint and message ID to retain history without duplicating turns.
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

_UNIT_ROOT = Path(__file__).resolve().parents[1]
_SOURCE_ROOT = _UNIT_ROOT / "agent"


def _prepare_runtime_env() -> None:
    # No cloud account or linked desktop is implied by an ABB Case. QuickJS
    # runs inside the container independently of the remote shell providers.
    for key, value in {
        "ENABLE_SANDBOX": "false",
        "ENABLE_CODE_INTERPRETER": "true",
        "CODE_INTERPRETER_PTC_TOOLS": "",
        "ENABLE_COMPUTER_USE": "false",
        "ENABLE_RECOMMEND_QUESTIONS": "false",
        "ENABLE_MCP": "false",
        "ENABLE_MEMORY": "false",
    }.items():
        os.environ.setdefault(key, value)
    os.environ.setdefault("CHECKPOINT_BACKEND", "disabled")
    # Unreachable endpoints: storage clients must not block Case startup.
    # QuickAgent.initialize is overridden to skip checkpointer factories.
    os.environ.setdefault("MONGODB_URL", "mongodb://127.0.0.1:1")
    os.environ.setdefault(
        "MONGODB_SERVER_SELECTION_TIMEOUT_MS",
        "500",
    )
    os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:1/0")


def _prepare_import_path() -> None:
    path = str(_SOURCE_ROOT.resolve())
    if path not in sys.path:
        sys.path.insert(0, path)


async def _case_checkpointer(thread_id=None):
    from langgraph.config import get_config

    return get_config()["configurable"]["context"].abb_checkpointer


async def _case_store():
    from langgraph.config import get_config

    return get_config()["configurable"]["context"].abb_store


@asynccontextmanager
async def _observed_search(*, presenter):
    from langchain_core.runnables.config import var_child_runnable_config
    from src.agents.core.node_utils import isolated_nested_graph_run

    # Native isolation drops parent graph state and callbacks. Restore only the
    # worker's observers alongside native guards so tool spans reach ABB.
    async with isolated_nested_graph_run(presenter=presenter):
        isolated = var_child_runnable_config.get() or {}
        observers = getattr(presenter, "abb_callbacks", ())
        callbacks = [*isolated.get("callbacks", ()), *observers]
        metadata = {**isolated.get("metadata", {}), **presenter.abb_metadata}
        token = var_child_runnable_config.set({
            **isolated, "callbacks": callbacks, "metadata": metadata,
        })
        try:
            yield
        finally:
            var_child_runnable_config.reset(token)


def _search_output(messages, handoff, suspended):
    # LambChat inserts tool evidence as synthetic HumanMessages after the request.
    latest_user = next((
        m for m in reversed(messages)
        if m.type == "human" and not m.additional_kwargs.get("lambchat_evidence_snapshot")
    ), None)
    if suspended or latest_user is None or latest_user.id != handoff["message_id"]:
        raise RuntimeError("LambChat Search did not complete this handoff")
    last = messages[-1]
    if last.type != "ai" or last.tool_calls or not last.text.strip():
        raise RuntimeError("LambChat Search ended without a completed response")
    return last.text


def _model_config() -> dict[str, Any]:
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is required for ABB model interception")
    model = os.environ.get("OPENAI_MODEL", "deepseek-chat")
    return {
        "value": model,
        "label": "ABB intercepted model",
        "provider": "openai",
        "api_key": api_key,
        "api_base": os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1",
        "api_format": "chat_completions",
        "enabled": True,
        "temperature": float(os.environ.get("ABB_LAMBCHAT_TEMPERATURE", "0.2")),
    }


class _LambChatQuickAgent:
    """Every turn starts in Quick. Only a native handoff can select Search."""

    def __init__(self) -> None:
        self._agent = None
        self._search = None
        self._default_thread = uuid.uuid4().hex

    def _ensure_agent(self):
        if self._agent is not None:
            return self._agent

        _prepare_runtime_env()
        _prepare_import_path()

        from langgraph.checkpoint.memory import MemorySaver
        from langgraph.store.memory import InMemoryStore

        self._store = InMemoryStore()

        from src.agents.core.base import GraphBuilder
        from src.agents.quick_agent.graph import QuickAgent
        from src.infra.llm.quota import QuotaChatMixin

        # ABB Cases have no LambChat user ledger / Mongo budgets. Skip metering
        # so LLMClient can call the intercepted OpenAI-compatible endpoint.
        async def _abb_quota_begin(self, messages, kwargs):
            del self, messages, kwargs
            return None

        async def _abb_quota_finish(self, *args, **kwargs):
            del self, args, kwargs
            return None

        QuotaChatMixin._quota_begin = _abb_quota_begin  # type: ignore[method-assign]
        QuotaChatMixin._quota_finish = _abb_quota_finish  # type: ignore[method-assign]

        class AbbQuickAgent(QuickAgent):
            """Same graph as upstream; MemorySaver only (no Mongo/PG)."""

            async def initialize(self) -> None:
                if self._initialized:
                    return
                self._checkpointer = MemorySaver()
                builder = GraphBuilder(self.state_class)
                self.build_graph(builder)
                self._graph = builder.compile(
                    checkpointer=self._checkpointer,
                    recursion_limit=self.recursion_limit,
                )
                self._initialized = True

        self._agent = AbbQuickAgent(enable_checkpointer=True)
        return self._agent

    def _message(self, value: Any) -> str:
        if isinstance(value, str):
            return value
        if isinstance(value, dict):
            if "input" in value and isinstance(value["input"], str):
                return value["input"]
            if "message" in value:
                return str(value["message"])
            messages = value.get("messages")
            if isinstance(messages, list) and messages:
                last = messages[-1]
                if isinstance(last, str):
                    return last
                if isinstance(last, tuple) and len(last) >= 2:
                    return str(last[1])
                content = getattr(last, "content", None)
                if content is not None:
                    return str(content)
                if isinstance(last, dict):
                    return str(last.get("content") or last.get("text") or last)
        raise TypeError("LambChat QuickAgent expects a text message or {input/messages/...}")

    def _config(self, config: dict | None) -> dict:
        merged = dict(config or {})
        configurable = dict(merged.get("configurable") or {})
        configurable["thread_id"] = str(configurable.get("thread_id") or self._default_thread)
        # Key present with None skips DB fallback lookup inside quick_agent_node.
        configurable["agent_options"] = {
            "model": os.environ.get("OPENAI_MODEL", "deepseek-chat"),
            "_resolved_model_config": _model_config(),
            "_resolved_fallback_model": None,
            "enable_thinking": "off",
        }
        configurable["allow_search_handoff"] = True
        merged["configurable"] = configurable
        return merged

    async def _run_search(self, state, config, handoff):
        from src.agents.search_agent import nodes
        from src.agents.search_agent.context import SearchAgentContext
        from src.agents.search_agent.graph import SearchAgent
        from src.infra.agent import AgentEventProcessor
        from src.infra.backend.context import current_session_id, current_user_id
        from src.infra.tool.web_fetch_tool import get_web_fetch_tool
        from src.infra.tool.web_search_providers import resolve_provider_chain
        from src.infra.tool.web_search_tool import get_web_search_tool
        from src.infra.task import steer
        from src.infra.writer.present import Presenter, PresenterConfig
        from src.kernel.config import settings

        if self._search is None:
            class WorkerEvents(AgentEventProcessor):
                async def _resolve_usage_cost(self, **kwargs):
                    # ABB meters intercepted requests. There is no LambChat price database.
                    return None, None

            nodes.AgentEventProcessor = WorkerEvents
            nodes.isolated_nested_graph_run = _observed_search
            # Replace the database factories in this worker. Resolve the
            # objects from the running graph, never from a global session.
            steer._steer_queue = steer.SteerQueue(redis=None)
            nodes.get_async_checkpointer = _case_checkpointer
            nodes.acreate_store = _case_store
            self._search = SearchAgent()
        if not self._search._initialized:
            await self._search.initialize()

        sid = state["session_id"]
        context = SearchAgentContext(session_id=sid, user_id=sid)
        context.abb_checkpointer = self._agent._checkpointer
        context.abb_store = self._store
        # No application login, UI approvals or account-backed integrations.
        # Deep Agents supplies workspace tools and LambChat supplies QuickJS.
        if settings.ENABLE_WEB_FETCH:
            context.tools.append(get_web_fetch_tool())
        if settings.ENABLE_WEB_SEARCH and resolve_provider_chain():
            context.tools.append(get_web_search_tool())
        presenter = Presenter(PresenterConfig(
            session_id=sid, agent_id="search", user_id=sid, enable_storage=False,
        ))
        callbacks = config.get("callbacks") or ()
        presenter.abb_callbacks = getattr(callbacks, "handlers", callbacks)
        presenter.abb_metadata = {
            k: v for k, v in (config.get("metadata") or {}).items() if k.startswith("abb_")
        }
        cfg = dict(config["configurable"])
        cfg.update(context=context, presenter=presenter, agent_options={
            **cfg["agent_options"],
            "_handoff_usage": handoff,
            "_resolved_supports_vision": False,
            "_resolved_image_url_mode": "url",
            "enable_code_interpreter": settings.ENABLE_CODE_INTERPRETER,
        })
        user_token = current_user_id.set(sid)
        session_token = current_session_id.set(sid)
        try:
            await self._search._graph.ainvoke(state, config={**config, "configurable": cfg})
            snapshot = await self._agent._graph.aget_state(config)
            messages = snapshot.values.get("messages", [])
            # A non-streaming model can finish without emitting presenter chunks.
            # Only accept the final answer to this exact handoff, never an old turn.
            output = _search_output(messages, handoff, presenter.hitl_suspended)
            return {"output": output, "messages": messages, "agent_handoff": handoff}
        finally:
            current_session_id.reset(session_token)
            current_user_id.reset(user_token)
            await context.close()

    async def ainvoke(self, value: Any, config: dict | None = None, **kwargs):
        del kwargs
        agent = self._ensure_agent()
        if not agent._initialized:
            await agent.initialize()

        run_config = self._config(config)
        run_config.setdefault("recursion_limit", agent.recursion_limit)
        state = {
            "input": self._message(value),
            "session_id": run_config["configurable"]["thread_id"],
            "messages": [],
            "output": "",
            "attachments": [],
        }
        result = await agent._graph.ainvoke(state, config=run_config)
        handoff = result.get("agent_handoff")
        if handoff is not None:
            if (
                not isinstance(handoff, dict)
                or handoff.get("agent_id") != "search"
                or not isinstance(handoff.get("message_id"), str)
                or not handoff["message_id"]
            ):
                raise ValueError("Invalid LambChat handoff")
            return await self._run_search(state, run_config, handoff)
        return {"output": result.get("output") or "", "messages": result.get("messages") or []}

    def invoke(self, value: Any, config: dict | None = None, **kwargs):
        return asyncio.run(self.ainvoke(value, config=config, **kwargs))


def create_graph():
    """Synchronous factory required by ABB LangGraph adapters."""

    return _LambChatQuickAgent()
