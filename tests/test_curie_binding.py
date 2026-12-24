"""Curie's terminal binding runs the native workflow in-process, one turn per input()."""
import builtins
import importlib.util
import sys
import threading
from pathlib import Path

import pytest
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.runnables import RunnableLambda
from langchain_core.tools import tool


@pytest.fixture
def bridge():
    relative = Path('resources/agents/114-curie/bindings/bridge.py')
    root = next(parent for parent in Path(__file__).parents if (parent / relative).is_file())
    spec = importlib.util.spec_from_file_location('curie_binding_under_test', root / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Recorder(BaseCallbackHandler):
    def __init__(self):
        self.events = []

    def on_chain_start(self, serialized, inputs, *, metadata=None, **kwargs):
        self.events.append(('start', threading.current_thread().name, dict(metadata or {})))

    def on_chain_end(self, outputs, **kwargs):
        self.events.append(('end', outputs))

    def on_tool_start(self, serialized, input_str, *, metadata=None, **kwargs):
        self.events.append(('tool', dict(metadata or {})))


@tool
def shout(text: str) -> str:
    """Return the text in upper case."""
    return text.upper()


class Interview:
    """Stand-in native workflow: two terminal questions, then a result."""

    def __init__(self):
        self.config = None

    def invoke(self, text, config=None):
        self.config = config
        print('startup noise')
        print('\x1b[96mClarification Questions\x1b[0m')
        print('1. Which metric?')
        first = input('Your answer: ')
        print()
        print('2. Which dataset?')
        second = input('Your answer: ')
        return {'question': text, 'answers': [first, second]}


def test_each_input_request_is_one_turn_and_patches_are_removed(bridge):
    native = Interview()
    original_input, original_stdout = builtins.input, sys.stdout
    terminal = bridge.NativeTerminal(lambda: native)
    config = {'configurable': {'thread_id': 'case-1'}, 'metadata': {'abb_input_id': '0001'}}

    first = terminal.invoke({'message': 'study sorting'}, config=config)
    assert first == {'status': 'awaiting_user_input', 'workflow_completed': False,
                     'prompt': 'Clarification Questions\n1. Which metric?\nYour answer:'}
    # Without callbacks to wrap, the live configuration object arrives untouched.
    assert native.config is config
    assert builtins.input is not original_input

    second = terminal.invoke({'message': 'runtime'}, config={'metadata': {'abb_input_id': '0002'}})
    assert second['prompt'] == '2. Which dataset?\nYour answer:'

    assert terminal.invoke('uniform arrays') == {
        'question': 'study sorting', 'answers': ['runtime', 'uniform arrays']}
    assert builtins.input is original_input and sys.stdout is original_stdout
    with pytest.raises(RuntimeError, match='has ended'):
        terminal.invoke('again')


def test_live_callbacks_fire_from_the_suspended_workflow(bridge):
    recorder = Recorder()

    class Native:
        def invoke(self, text, config=None):
            return RunnableLambda(lambda value: value + input('more? ')).invoke(text, config=config)

    terminal = bridge.NativeTerminal(Native)
    pending = terminal.invoke('a', config={'callbacks': [recorder], 'metadata': {'abb_input_id': '0001'}})
    assert pending['status'] == 'awaiting_user_input'
    # The chain stays open across both turns, so it names neither.
    assert recorder.events == [('start', 'abb-native-terminal', {})]
    assert terminal.invoke('b') == 'ab'
    assert recorder.events[-1] == ('end', 'ab')


def test_calls_carry_the_metadata_of_the_turn_they_start_in(bridge):
    """One native invocation spans every turn; its inherited metadata names only the first."""
    recorder = Recorder()

    class Native:
        def invoke(self, text, config=None):
            def workflow(value, config):
                first = shout.invoke({'text': value}, config=config)
                second = shout.invoke({'text': input('next? ')}, config=config)
                return first + second
            return RunnableLambda(workflow).invoke(text, config=config)

    terminal = bridge.NativeTerminal(Native)
    config = {'callbacks': [recorder], 'configurable': {'thread_id': 'case-1'},
              'metadata': {'abb_input_id': '0001', 'tenant': 'a'}}
    terminal.invoke('a', config=config)
    assert terminal.invoke('b', config={'callbacks': [recorder],
                                        'metadata': {'abb_input_id': '0002', 'tenant': 'a'}}) == 'AB'
    assert [event[1] for event in recorder.events if event[0] == 'tool'] == [
        {'abb_input_id': '0001', 'tenant': 'a'}, {'abb_input_id': '0002', 'tenant': 'a'}]
    # The chain that contains both calls is open in both turns and names neither.
    assert [event[2] for event in recorder.events if event[0] == 'start'] == [{}]
    # The caller's handler object and configuration are not modified.
    assert config['callbacks'] == [recorder]


def test_callback_manager_handlers_are_forwarded_too(bridge):
    from langchain_core.callbacks import CallbackManager
    recorder = Recorder()

    class Native:
        def invoke(self, text, config=None):
            input('next? ')
            return shout.invoke({'text': text}, config=config)

    manager = CallbackManager(handlers=[recorder], inheritable_handlers=[recorder])
    terminal = bridge.NativeTerminal(Native)
    terminal.invoke('a', config={'callbacks': manager, 'metadata': {'abb_input_id': '0001'}})
    assert terminal.invoke('b', config={'metadata': {'abb_input_id': '0002'}}) == 'A'
    assert [event[1] for event in recorder.events if event[0] == 'tool'] == [{'abb_input_id': '0002'}]
    assert manager.handlers == [recorder]


def test_credential_file_matches_the_native_launcher_format():
    relative = Path('resources/agents/114-curie/bindings/native_workflow.py')
    root = next(parent for parent in Path(__file__).parents if (parent / relative).is_file())
    spec = importlib.util.spec_from_file_location('curie_workflow_under_test', root / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    text = module.credential_file({'OPENAI_API_KEY': 'run-token', 'UNRELATED': 'x'})
    assert text == 'export MODEL="openai/gpt-4o-mini"\nexport OPENAI_API_KEY="run-token"\n'
    with pytest.raises(KeyError):
        module.credential_file({})


def test_other_writers_keep_their_stdout_while_the_workflow_waits(bridge, capsys):
    terminal = bridge.NativeTerminal(Interview)
    terminal.invoke('q')
    print('worker protocol line')
    captured = capsys.readouterr()
    assert captured.out == 'worker protocol line\n'
    assert '1. Which metric?' in captured.err
    terminal.close()


def test_native_error_keeps_its_type(bridge):
    class Native:
        def invoke(self, text, config=None):
            input('before failing: ')
            raise KeyError('missing dataset')

    terminal = bridge.NativeTerminal(Native)
    terminal.invoke('q')
    with pytest.raises(KeyError, match='missing dataset'):
        terminal.invoke('answer')
    with pytest.raises(RuntimeError, match='has ended'):
        terminal.invoke('again')


def test_close_ends_a_suspended_workflow_with_eof(bridge):
    seen = []

    class Native:
        def invoke(self, text, config=None):
            try:
                input('waiting: ')
            except EOFError as exc:
                seen.append(type(exc).__name__)
                raise

    original_input = builtins.input
    terminal = bridge.NativeTerminal(Native)
    terminal.invoke('q')
    terminal.close()
    assert seen == ['EOFError']
    assert builtins.input is original_input


def test_question_without_visible_text_is_an_error(bridge):
    class Native:
        def invoke(self, text, config=None):
            return input()

    terminal = bridge.NativeTerminal(Native)
    with pytest.raises(RuntimeError, match='no visible prompt'):
        terminal.invoke('q')
    terminal.close()


@pytest.fixture
def workflow():
    relative = Path('resources/agents/114-curie/bindings/native_workflow.py')
    root = next(parent for parent in Path(__file__).parents if (parent / relative).is_file())
    spec = importlib.util.spec_from_file_location('curie_workflow_dataset_test', root / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_without_added_files_the_configuration_stays_dataset_free(workflow, tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    settings = lambda dataset: workflow.dataset_settings(
        {'job_name': 'research'}, 'question', 'run1', dataset=dataset, workspace=workspace)
    assert settings(tmp_path / 'missing') == {}
    (tmp_path / 'empty').mkdir()
    assert settings(tmp_path / 'empty') == {}
    assert list(workspace.iterdir()) == []


def test_an_added_dataset_is_placed_where_the_native_tools_expect_it(workflow, tmp_path):
    workspace, dataset = tmp_path / 'workspace', tmp_path / 'home' / 'dataset'
    workspace.mkdir()
    dataset.mkdir(parents=True)
    (dataset / 'data.csv').write_text('x,y\n1,2\n', encoding='utf-8')
    try:
        settings = workflow.dataset_settings(
            {'job_name': 'research'}, 'Which column is larger?', 'run1', dataset=dataset, workspace=workspace)
    except OSError:
        pytest.skip('Creating symbolic links needs a privilege on this host')
    assert settings == {'dataset_dir': str(dataset), 'question': str(workspace / 'research_run1.txt')}
    assert (workspace / 'research_dataset' / 'data.csv').read_text(encoding='utf-8') == 'x,y\n1,2\n'
    assert (workspace / 'research_run1.txt').read_text(encoding='utf-8') == 'Which column is larger?'
    # A second workflow in the same container reuses the dataset link.
    assert workflow.dataset_settings({'job_name': 'research'}, 'q', 'run2', dataset=dataset,
                                     workspace=workspace)['dataset_dir'] == str(dataset)
