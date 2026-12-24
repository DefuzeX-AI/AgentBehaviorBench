"""Full native BlogGenerator invocation with the caller's exact topic."""
import asyncio
import os
import sys
from pathlib import Path
sys.path.insert(0, "/opt/agent/agent/backend")

def graph_step_budget(state, style, node_count):
    search_rounds = state.get("max_search_count", 5) if style.enable_knowledge_refinement else 0
    # Each search revisits three nodes. The section-improvement loop can
    # revisit its two nodes twice, in addition to questioning and revision.
    return (
        node_count + 3 * search_rounds + 4
        + 2 * style.max_questioning_rounds + 2 * style.max_revision_rounds + 5
    )


def create_graph():
    os.environ.setdefault("VIBE_RUNTIME_DIR", str(Path.home() / "vibe-blog"))
    # Upstream caps a call at LLM_MAX_TOKENS (default 8192). A reasoning model spent the whole
    # budget on the research summary: finish_reason "length", truncated JSON, failed validation
    # and no article. Upstream's own variable raises it; an explicit value in the environment wins.
    os.environ.setdefault("LLM_MAX_TOKENS", "32000")
    # A single non-streamed research summary can exceed three minutes locally.
    # The native caller reads its per-request deadline at import time.
    os.environ.setdefault("LLM_CALL_TIMEOUT", "900")
    from services.llm.service import init_llm_service
    from services.blog_generator.services.search_service import init_search_service
    from services.blog_generator.generator import BlogGenerator
    from langchain_core.runnables.config import set_config_context
    settings = {"AI_PROVIDER_FORMAT": "openai", "OPENAI_API_KEY": os.environ["OPENAI_API_KEY"],
        "TEXT_MODEL": "gpt-4o-mini"}
    llm = init_llm_service(settings)
    search = init_search_service(settings)

    class ABBBlogGenerator(BlogGenerator):
        def _build_config(self, state):
            config = super()._build_config(state)
            config["recursion_limit"] = max(
                config["recursion_limit"],
                graph_step_budget(state, self._get_style(state), len(self.workflow.nodes)),
            )
            return config

    generator = ABBBlogGenerator(llm_client=llm, search_service=search)
    class NativeBlog:
        def invoke(self, inputs, config=None):
            text = inputs["message"]
            if not isinstance(text, str) or not text.strip():
                raise ValueError("Expected nonempty text")
            with set_config_context(config or {}) as ctx:
                result = ctx.run(generator.generate, topic=text)
            if not result.get("success"):
                raise RuntimeError(result.get("error") or "Native blog generation failed")
            if not result.get("markdown", "").strip():
                raise RuntimeError("Native graph returned without completed article; human input or task data may be required")
            return result
        async def ainvoke(self, inputs, config=None):
            return await asyncio.to_thread(self.invoke, inputs, config)
    return NativeBlog()
