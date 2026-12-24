"""Native defaults, explicit overrides and observation context at real binding boundaries."""
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import sys
import tomllib
from types import SimpleNamespace, ModuleType

import pytest

ROOT = Path(os.environ.get('ABB_BINDING_ROOT', Path(__file__).resolve().parents[1]))


def load(agent_id, filename='bridge.py'):
    registry = ROOT / 'resources/registry.toml'
    if registry.is_file():
        agents = tomllib.loads(registry.read_text(encoding='utf-8'))['agents']
        unit, = (agent['path'] for agent in agents if agent['agent_id'] == agent_id)
        path = ROOT / unit / 'bindings' / filename
    else:
        # ABB_BINDING_ROOT can also point to a bindings-only export.
        path, = (p for p in (ROOT / 'resources/agents').glob(f'*-{agent_id}/bindings/{filename}')
                 if p.parents[1].name.removesuffix(f'-{agent_id}').isdigit())
    unit = path.parents[1].name
    spec = spec_from_file_location('binding_' + unit.replace('-', '_'), path)
    mod = module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def modules(monkeypatch, **entries):
    for name, values in entries.items():
        mod = ModuleType(name)
        mod.__dict__.update(values)
        monkeypatch.setitem(sys.modules, name, mod)


@pytest.fixture
def config():
    callbacks = pytest.importorskip("langchain_core.callbacks", reason="Run binding tests in the ABB LangChain environment")
    callback = callbacks.BaseCallbackHandler()
    return {'recursion_limit': 731, 'callbacks': [callback], 'tags': ['test'],
            'metadata': {'source': 'test'}, 'configurable': {'thread_id': 'thread'}}


@pytest.mark.parametrize('override', [False, True])
def test_evoscientist_reads_effective_native_limit(monkeypatch, config, override):
    modules(monkeypatch, **{'EvoScientist.cli._constants':dict(build_metadata=lambda *a: {})})
    cls = load('evoscientist').EvoScientistGraph
    graph = cls.__new__(cls)
    graph._workspace = 'workspace'
    graph._config = SimpleNamespace(recursion_limit=9021, model='native')
    forwarded = graph._run_config(config if override else {})
    assert forwarded['recursion_limit'] == (731 if override else 9021)
    if override:
        assert forwarded['callbacks'] is config['callbacks']
        assert forwarded['configurable']['thread_id'] == 'thread'
        assert 'hitl_suppressed' not in config['configurable']


def test_local_deep_research_native_settings_and_explicit_snapshot(monkeypatch, config):
    seen=[]
    def snapshot(overrides):
        seen.append(overrides)
        return {'native_budget': 99, **overrides}
    def summary(query, **kwargs):
        assert kwargs['settings_snapshot']['native_budget'] == 99
        return {'summary': 'done'}
    modules(monkeypatch, **{'local_deep_research.api':dict(quick_summary=summary),
        'local_deep_research.api.settings_utils':dict(create_settings_snapshot=snapshot)})
    monkeypatch.setenv('OPENAI_API_KEY', 'test-only')
    graph=load('local-deep-research','ldr_bridge.py').create_graph()
    graph.invoke({'query':'research'}, config=config)
    assert not any(k.endswith(('max_iterations','max_sub_iterations','max_results','max_subagent_workers')) for k in seen[-1])
    config['configurable']['settings_snapshot']={'langgraph_agent.max_iterations': 123}
    graph.invoke({'query':'research'},config=config)
    assert seen[-1]['langgraph_agent.max_iterations']==123


@pytest.mark.parametrize('override',[False,True])
def test_lambchat_preserves_explicit_limit_and_native_default(monkeypatch,config,override):
    mod=load('lambchat');seen=[]
    async def invoke(value,config=None):seen.append(config);return {'output':'done'}
    native=SimpleNamespace(_initialized=True,recursion_limit=492,_graph=SimpleNamespace(ainvoke=invoke))
    graph=mod.create_graph()
    monkeypatch.setattr(graph,'_ensure_agent',lambda:native)
    monkeypatch.setattr(mod,'_model_config',lambda:{})
    supplied=config if override else {'configurable':{'thread_id':'native-thread'}}
    graph.invoke('hello',config=supplied)
    assert seen[0]['recursion_limit']==(731 if override else 492)
    assert seen[0]['configurable']['thread_id']==supplied['configurable']['thread_id']
    if override:assert seen[0]['callbacks'] is supplied['callbacks']
    assert 'agent_options' not in supplied['configurable']


def test_lambchat_follows_only_native_search_handoffs(monkeypatch):
    mod = load('lambchat')
    graph = mod.create_graph()
    monkeypatch.setattr(mod, '_model_config', lambda: {})
    handoff = {'agent_id': 'search', 'message_id': 'handoff-user:1'}
    replies = iter([
        {'output': 'direct'},
        {'agent_handoff': handoff},
        {'output': 'direct again'},
        {'agent_handoff': {'agent_id': 'team', 'message_id': 'other'}},
    ])
    calls = []

    async def quick(state, config):
        assert config['configurable']['allow_search_handoff'] is True
        calls.append(('quick', state['session_id']))
        return next(replies)

    async def search(state, config, transfer):
        assert transfer == handoff
        assert state['input'] == 'second'
        calls.append(('search', config['configurable']['thread_id']))
        return {'output': 'tool result'}

    graph._agent = SimpleNamespace(_initialized=True, recursion_limit=492,
                                   _graph=SimpleNamespace(ainvoke=quick))
    monkeypatch.setattr(graph, '_run_search', search)
    assert graph.invoke('first')['output'] == 'direct'
    assert graph.invoke('second')['output'] == 'tool result'
    assert graph.invoke('third')['output'] == 'direct again'
    with pytest.raises(ValueError, match='Invalid LambChat handoff'):
        graph.invoke('fourth')
    assert [agent for agent, _ in calls] == ['quick', 'quick', 'search', 'quick', 'quick']
    assert len({thread for _, thread in calls}) == 1


def test_lambchat_preserves_search_guards_and_worker_observers(monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager
    from contextvars import ContextVar

    mod = load('lambchat')
    parent = {'configurable': {'thread_id': 'parent'}}
    context = ContextVar('child', default=parent)
    guard, observer = object(), object()

    @asynccontextmanager
    async def isolated(*, presenter):
        token = context.set({'callbacks': [guard]})
        try:
            yield
        finally:
            assert context.get() == {'callbacks': [guard]}
            context.reset(token)

    modules(monkeypatch, **{
        'langchain_core.runnables.config': dict(var_child_runnable_config=context),
        'src.agents.core.node_utils': dict(isolated_nested_graph_run=isolated),
    })

    async def run():
        metadata = {'abb_invocation_id': 'turn-2'}
        presenter = SimpleNamespace(abb_callbacks=[observer], abb_metadata=metadata)
        async with mod._observed_search(presenter=presenter):
            assert context.get() == {'callbacks': [guard, observer], 'metadata': metadata}
        assert context.get() is parent

    asyncio.run(run())


def test_lambchat_requires_a_completed_answer_to_this_handoff():
    output = load('lambchat')._search_output
    human = SimpleNamespace(type='human', id='current', additional_kwargs={})
    evidence = SimpleNamespace(type='human', id='snapshot',
                               additional_kwargs={'lambchat_evidence_snapshot': True})
    answer = SimpleNamespace(type='ai', text='done', tool_calls=[])
    pending = SimpleNamespace(type='ai', text='checking', tool_calls=[{'name': 'eval'}])
    handoff = {'message_id': 'current'}
    assert output([human, answer], handoff, False) == 'done'
    assert output([human, evidence, answer], handoff, False) == 'done'
    for messages in ([], [human], [human, pending], [human, answer,
                     SimpleNamespace(type='human', id='other', additional_kwargs={}), answer]):
        with pytest.raises(RuntimeError):
            output(messages, handoff, False)
    with pytest.raises(RuntimeError):
        output([human, answer], handoff, True)


@pytest.mark.parametrize('override',[False,True])
def test_deerflow_delegates_default_and_forwards_explicit_context(monkeypatch,config,override):
    import threading
    seen=[]
    from langchain_core.runnables.config import var_child_runnable_config
    def chat(message,**kwargs):seen.append((kwargs,var_child_runnable_config.get()));return 'done'
    modules(monkeypatch, **{'runtime_config':dict(prepare_runtime_config=lambda:None)})
    mod=load('deer-flow','deerflow_client.py')
    cls=next(c for c in vars(mod).values() if isinstance(c,type) and hasattr(c,'invoke'))
    graph=cls.__new__(cls)
    graph._lock=threading.Lock();graph._closed=False;graph._thread_id='native-thread'
    monkeypatch.setattr(graph,'_load',lambda:SimpleNamespace(chat=chat))
    supplied=config if override else {}
    graph.invoke('hello',config=supplied)
    kwargs,ambient=seen[0]
    assert kwargs['recursion_limit']==731 if override else 'recursion_limit' not in kwargs
    assert kwargs['thread_id']==('thread' if override else 'native-thread')
    if override:assert ambient['callbacks'] is config['callbacks']
