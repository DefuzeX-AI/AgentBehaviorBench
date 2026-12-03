"""Open Interpreter ACP launcher: the native harness is pinned for every selected model."""
import importlib.util
import tomllib

import pytest

from tests.registered_agents import unit

KEY = 'synthetic-selected-key'
BASE = {
    'ABB_AGENT_MODEL_API_KEY': KEY,
    'ABB_AGENT_MODEL_BASE_URL': 'https://openrouter.ai/api/v1/',
}


def launcher():
    spec = importlib.util.spec_from_file_location(
        'open_interpreter_launch', unit('open-interpreter') / 'bootstrap/launch.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Without an explicit harness the pinned release selects "claude-code-bare" for
# non-GLM model IDs, which rejects wire_api = "chat" and ends the ACP turn empty.
@pytest.mark.parametrize('model', ['deepseek/deepseek-v4.1-flash-1017', 'deepseek-chat', 'glm-5.1'])
def test_config_pins_native_harness_with_chat_wire(model):
    command, env, text = launcher().prepare(dict(BASE, ABB_AGENT_MODEL=model))
    config = tomllib.loads(text)
    assert config['harness'] == ''
    assert config['model'] == model
    provider = config['model_providers'][config['model_provider']]
    assert provider['wire_api'] == 'chat'
    assert provider['base_url'] == 'https://openrouter.ai/api/v1'
    assert provider['env_key'] == 'ABB_AGENT_MODEL_API_KEY'
    assert KEY not in text
    assert KEY not in ' '.join(command)
