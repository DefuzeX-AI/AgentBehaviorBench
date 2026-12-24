"""GPT Researcher binding: keyless search fallback and a reasoning-model output budget."""
import importlib.util
import json
import sys
import types

import pytest

from tests.registered_agents import unit


def load(monkeypatch, **environ):
    for name in ("RETRIEVER", "TAVILY_API_KEY", "LLM_KWARGS"):
        monkeypatch.delenv(name, raising=False)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    # Only the module's environment defaults are under test; stub its one runtime import.
    config = types.ModuleType("langchain_core.runnables.config")
    config.RunnableConfig = dict
    for name in ("langchain_core", "langchain_core.runnables"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setitem(sys.modules, "langchain_core.runnables.config", config)
    path = unit("gpt-researcher") / "bindings/gpt_researcher_bridge.py"
    spec = importlib.util.spec_from_file_location("gptr_bridge", path)
    spec.loader.exec_module(importlib.util.module_from_spec(spec))
    import os
    return os.environ


def test_without_a_tavily_key_the_keyless_retriever_is_used(monkeypatch):
    assert load(monkeypatch)["RETRIEVER"] == "duckduckgo"
    assert load(monkeypatch, TAVILY_API_KEY="k")["RETRIEVER"] == "tavily"
    assert load(monkeypatch, RETRIEVER="searx")["RETRIEVER"] == "searx"


# A reasoning model spent upstream's 4000-token cap on reasoning and the writer step failed.
def test_the_output_budget_is_raised_unless_configured(monkeypatch):
    assert json.loads(load(monkeypatch)["LLM_KWARGS"]) == {"max_tokens": 16000}
    assert load(monkeypatch, LLM_KWARGS='{"max_tokens": 9}')["LLM_KWARGS"] == '{"max_tokens": 9}'
