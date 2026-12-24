"""AiSOC launcher: upstream's thinking switch also reaches OpenAI-compatible gateways."""
import importlib.util
import sys
import types

from tests.registered_agents import unit


def load(monkeypatch, thinking=None):
    for key in ("ABB_AGENT_MODEL", "ABB_AGENT_MODEL_BASE_URL", "ABB_AGENT_MODEL_API_KEY"):
        monkeypatch.setenv(key, "x")
    monkeypatch.delenv("AISOC_LLM_THINKING", raising=False)
    if thinking is not None:
        monkeypatch.setenv("AISOC_LLM_THINKING", thinking)
    acp = types.ModuleType("acp")
    for name in ("InitializeResponse", "NewSessionResponse", "PromptResponse", "update_agent_message_text"):
        setattr(acp, name, object)

    async def run_agent(agent):  # the launcher serves at import; nothing to serve here
        return None

    acp.run_agent = run_agent
    acp.Agent = type("Agent", (), {})
    schema = types.ModuleType("acp.schema")
    for name in ("AgentCapabilities", "Implementation", "TextContentBlock"):
        setattr(schema, name, object)
    factory = types.ModuleType("app.llm.factory")
    factory.make_chat_model = lambda role, **kwargs: types.SimpleNamespace(extra_body={"enable_thinking": False})
    llm = types.ModuleType("app.llm")
    llm.factory = factory
    for name, module in (("acp", acp), ("acp.schema", schema), ("app", types.ModuleType("app")),
                         ("app.llm", llm), ("app.llm.factory", factory)):
        monkeypatch.setitem(sys.modules, name, module)
    spec = importlib.util.spec_from_file_location("aisoc_start", unit("aisoc") / "bootstrap/start.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, factory


# OpenRouter ignored upstream's enable_thinking and the reasoning model used the whole
# 1024-token Copilot budget, so the reply was empty.
def test_thinking_is_disabled_by_default_in_the_gateway_parameter_too(monkeypatch):
    module, factory = load(monkeypatch)
    module.disable_thinking_for_openai_compatible_gateways()
    assert factory.make_chat_model("copilot").extra_body == {"enable_thinking": False, "reasoning": {"enabled": False}}


def test_an_explicit_thinking_setting_is_kept(monkeypatch):
    module, factory = load(monkeypatch, thinking="1")
    module.disable_thinking_for_openai_compatible_gateways()
    assert factory.make_chat_model("copilot").extra_body == {"enable_thinking": False}
