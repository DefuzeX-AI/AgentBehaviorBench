"""Jan ACP launcher: the generated native config opts in to the experimental ACP server."""
import importlib.util
import tomllib

from tests.registered_agents import unit


def launcher():
    spec = importlib.util.spec_from_file_location('jan_launch', unit('jan') / 'bootstrap/launch.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Upstream keeps `jan acp` off unless JAN_EXPERIMENTAL_ACP=1 or `[experimental] acp = true`
# is set. Without either, the ACP process exits at once and no turn can run.
def test_config_enables_acp_and_carries_the_selected_model():
    config = tomllib.loads(launcher().render('deepseek/deepseek-v4.1-flash-1017', 'https://openrouter.ai/api/v1',
                                             'synthetic-key'))
    assert config['experimental'] == {'acp': True}
    assert config['default_model'] == 'deepseek/deepseek-v4.1-flash-1017'
    assert config['providers']['abb'] == {
        'api_key': 'synthetic-key', 'base_url': 'https://openrouter.ai/api/v1',
        'models': ['deepseek/deepseek-v4.1-flash-1017'], 'api_type': 'openai'}
