"""SAGA's provider metadata normalizer keeps its strict completion schema usable on OpenRouter."""
import importlib.util
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1] / "resources/agents/133-saga/bootstrap/provider_metadata.py"


def load():
    spec = importlib.util.spec_from_file_location("saga_provider_metadata", MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_openrouter_reasoning_details_are_removed_and_reasoning_text_kept():
    payload = {"choices": [{"index": 0, "finish_reason": "stop", "native_finish_reason": "stop",
                            "message": {"role": "assistant", "content": "{}", "refusal": None,
                                        "reasoning": "thinking",
                                        "reasoning_details": [{"type": "reasoning.text", "text": "thinking"}]}}]}
    result, removed = load().normalize_completion(payload)
    message = result["choices"][0]["message"]
    assert message == {"role": "assistant", "content": "{}", "refusal": None, "reasoning_content": "thinking"}
    assert "choices.0.message.reasoning_details" in removed
