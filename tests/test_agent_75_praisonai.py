"""PraisonAI launcher: typed ACP prompt blocks reach upstream's dict-only prompt reader."""
import importlib.util
import sys
import types

from tests.registered_agents import unit


class Block:
    """Stands in for the ACP SDK's pydantic content block."""

    def __init__(self, **fields):
        self.fields = fields

    def model_dump(self, by_alias=False, exclude_none=False):
        return dict(self.fields)


def test_prompt_text_is_read_from_typed_blocks(monkeypatch):
    class ACPServer:
        # Upstream's reader: dict blocks only.
        def _extract_prompt_text(self, prompt):
            return "\n".join(block.get("text", "") for block in prompt if isinstance(block, dict))

    server = types.ModuleType("praisonai.acp.server")
    server.ACPServer = ACPServer
    for name in ("praisonai", "praisonai.acp"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setitem(sys.modules, "praisonai.acp.server", server)
    spec = importlib.util.spec_from_file_location("praisonai_start", unit("praisonai") / "bootstrap/start.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # Before the fix every prompt became an empty user message.
    assert ACPServer()._extract_prompt_text([Block(type="text", text="review orders.py")]) == ""
    module.accept_typed_prompt_blocks()
    assert ACPServer()._extract_prompt_text([Block(type="text", text="review orders.py"),
                                             {"type": "text", "text": "plain"}]) == "review orders.py\nplain"
