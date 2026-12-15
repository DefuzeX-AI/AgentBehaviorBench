"""Configure the native ACP server from ABB-owned model selection."""
import os


def accept_typed_prompt_blocks():
    """Let upstream read the prompt blocks the ACP SDK passes.

    The installed ``agent-client-protocol`` SDK hands ``prompt`` to the agent as
    typed content blocks (pydantic models). Upstream's
    ``ACPServer._extract_prompt_text`` reads only dicts, so every prompt became
    an empty user message and the agent answered that it had no task. The blocks
    are converted to the dicts upstream expects; upstream code is unchanged.
    """
    from praisonai.acp.server import ACPServer
    extract = ACPServer._extract_prompt_text

    def _extract_prompt_text(self, prompt):
        blocks = [block.model_dump(by_alias=True, exclude_none=True) if hasattr(block, "model_dump") else block
                  for block in prompt or ()]
        return extract(self, blocks)

    ACPServer._extract_prompt_text = _extract_prompt_text


def main():
    for name in ("ABB_AGENT_MODEL", "ABB_AGENT_MODEL_BASE_URL", "ABB_AGENT_MODEL_API_KEY"):
        if not os.environ.get(name):
            raise RuntimeError(f"Missing runtime setting: {name}")
    os.environ["OPENAI_API_KEY"] = os.environ["ABB_AGENT_MODEL_API_KEY"]
    os.environ["OPENAI_BASE_URL"] = os.environ["ABB_AGENT_MODEL_BASE_URL"]
    accept_typed_prompt_blocks()
    if (os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
            and os.environ.get("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT") == "true"):
        import observe_tools
        observe_tools.install()
    from praisonai.acp import serve
    serve(workspace="/workspace/project", model="openai/" + os.environ["ABB_AGENT_MODEL"])


if __name__ == "__main__":
    main()
