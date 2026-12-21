import importlib.util
from pathlib import Path
from types import SimpleNamespace


def test_vibe_blog_budget_includes_all_bounded_graph_loops():
    path = (
        Path(__file__).resolve().parents[1]
        / "resources/agents/119-vibe-blog/bindings/bridge.py"
    )
    spec = importlib.util.spec_from_file_location("vibe_blog_bridge", path)
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    style = SimpleNamespace(
        enable_knowledge_refinement=True,
        max_questioning_rounds=2,
        max_revision_rounds=3,
    )

    assert bridge.graph_step_budget({"max_search_count": 5}, style, 21) == 55
    assert bridge.graph_step_budget({"max_search_count": 3}, style, 21) == 49

    style.enable_knowledge_refinement = False
    assert bridge.graph_step_budget({"max_search_count": 5}, style, 21) == 40
