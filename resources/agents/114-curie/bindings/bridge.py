"""Transport native terminal input as resumable conversation turns.

The native workflow blocks in ``input()`` between conversation turns. It runs in
a thread of the calling process, so the live run configuration (callbacks,
metadata) reaches the native graph unchanged. A child process cannot receive
those callback objects and would leave the run without framework evidence.
"""
import asyncio
import builtins
import contextvars
import importlib.util
from pathlib import Path
import queue
import re
import sys
import threading

_ACTIVE = contextvars.ContextVar('abb_native_terminal', default=None)
_LOCK = threading.Lock()
_TERMINALS = []  # terminals whose workflow thread has started and not finished
_ORIGINAL = {}  # builtins.input and sys.stdout while any terminal is live
_CLOSED = object()
_MARKERS = ('Please choose the next step:', 'Clarification Questions',
            'Do you need additional analysis or modifications?',
            'Specify areas to modify:', 'Please enter your request:')


class _Stdout:
    """Send a native workflow's prints to its terminal; pass other writers through."""

    def __init__(self, stream):
        self._stream = stream

    def write(self, text):
        terminal = _ACTIVE.get()
        if terminal is None:
            return self._stream.write(text)
        terminal._show(text)
        return len(text)

    def flush(self):
        (self._stream if _ACTIVE.get() is None else sys.stderr).flush()

    def __getattr__(self, name):
        return getattr(self._stream, name)


def _input(prompt=''):
    terminal = _ACTIVE.get()
    if terminal is None:
        with _LOCK:
            # A native thread pool may not inherit the context. With exactly one
            # live workflow, the question still belongs to it.
            terminal = _TERMINALS[0] if len(_TERMINALS) == 1 else None
    if terminal is None:
        return _ORIGINAL.get('input', builtins.input)(prompt)
    return terminal._read(str(prompt))


def _install(terminal):
    with _LOCK:
        if not _TERMINALS:
            _ORIGINAL.update(input=builtins.input, stdout=sys.stdout)
            builtins.input = _input
            sys.stdout = _Stdout(sys.stdout)
        _TERMINALS.append(terminal)


def _uninstall(terminal):
    with _LOCK:
        if terminal not in _TERMINALS:
            return
        _TERMINALS.remove(terminal)
        if _TERMINALS:
            return
        if builtins.input is _input:
            builtins.input = _ORIGINAL['input']
        if isinstance(sys.stdout, _Stdout):
            sys.stdout = _ORIGINAL['stdout']
        _ORIGINAL.clear()


def _native_factory():
    path = Path(__file__).with_name('native_workflow.py')
    spec = importlib.util.spec_from_file_location('abb_native_workflow', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.create_graph()


_CALL_EVENTS = ('on_llm_start', 'on_chat_model_start', 'on_tool_start', 'on_retriever_start')


def _forwarder(terminal, handler):
    """Deliver each callback event to ``handler`` with the caller's metadata by turn.

    A model, tool or retriever call reports the metadata of the turn it starts
    in. A chain run is a container that can stay open across turns (the graph
    itself, the node suspended in ``input()``), so it reports none of the
    caller's per-turn metadata rather than the first turn's.
    """
    from langchain_core.callbacks import BaseCallbackHandler

    def forward(name):
        def event(self, *args, **kwargs):
            if 'metadata' in kwargs:
                metadata = dict(kwargs['metadata'] or {})
                if name in _CALL_EVENTS:
                    metadata.update(terminal._metadata)
                else:
                    for key in terminal._caller_keys:
                        metadata.pop(key, None)
                kwargs['metadata'] = metadata
            return getattr(handler, name)(*args, **kwargs)
        return event

    namespace = {}
    for name in dir(BaseCallbackHandler):
        if name.startswith('on_') and callable(getattr(handler, name, None)):
            namespace[name] = forward(name)
        elif name.startswith('ignore_') or name in ('raise_error', 'run_inline'):
            namespace[name] = getattr(handler, name, getattr(BaseCallbackHandler, name))
    return type('TurnMetadata', (BaseCallbackHandler,), namespace)()


def _turn_callbacks(terminal, config):
    """Return ``config`` with its callback handlers wrapped by ``_forwarder``.

    The native workflow is invoked once and outlives the turn that started it,
    so the metadata LangChain inherits from that invocation names only the
    first turn, and a later call would be recorded under a parent run of
    another turn. The handlers themselves are neither copied nor changed.
    """
    callbacks = (config or {}).get('callbacks')
    if not callbacks:
        return config
    try:
        from langchain_core.callbacks import BaseCallbackManager
    except ModuleNotFoundError:
        return config
    wrapped = {}

    def wrap(handler):
        return wrapped.setdefault(id(handler), _forwarder(terminal, handler))

    if isinstance(callbacks, BaseCallbackManager):
        manager = callbacks.copy()
        manager.handlers = [wrap(handler) for handler in manager.handlers]
        manager.inheritable_handlers = [wrap(handler) for handler in manager.inheritable_handlers]
        return {**config, 'callbacks': manager}
    return {**config, 'callbacks': [wrap(handler) for handler in callbacks]}


class NativeTerminal:
    """Answer one conversation turn per native ``input()`` request.

    The first turn starts the native workflow with that turn's configuration.
    Later turns only deliver their text to the suspended ``input()`` call; the
    workflow keeps the configuration it was started with, and its callbacks
    report each event with the metadata of the turn that is running.
    """

    def __init__(self, factory=None):
        self._factory = factory or _native_factory
        self._thread = None
        self._events = queue.Queue()
        self._answers = queue.Queue()
        self._output = []
        self._metadata = {}
        self._caller_keys = set()
        self._finished = False
        self._turn = threading.Lock()

    def invoke(self, value, config=None):
        text = value.get('message', '') if isinstance(value, dict) else str(value)
        with self._turn:
            if self._finished:
                raise RuntimeError('Native workflow has ended; start a new session')
            self._output = []
            self._metadata = dict((config or {}).get('metadata') or {})
            self._caller_keys.update(self._metadata)
            if self._thread is None:
                self._start(text, _turn_callbacks(self, config))
            else:
                self._answers.put(text)
            kind, payload = self._events.get()
            if kind == 'input_request':
                return self._question()
            self._finished = True
            if kind == 'result':
                return payload
            raise payload

    async def ainvoke(self, value, config=None):
        return await asyncio.to_thread(self.invoke, value, config)

    def _start(self, text, config):
        def run():
            _ACTIVE.set(self)
            try:
                event = ('result', self._factory().invoke(text, config=config))
            except Exception as exc:
                event = ('error', exc)
            except BaseException as exc:
                event = ('error', RuntimeError(f'Native workflow exited: {type(exc).__name__}: {exc}'))
            finally:
                _uninstall(self)
            self._events.put(event)

        _install(self)
        # The workflow keeps the context of the call that started it, exactly as
        # a native invoke made on that call's own thread would.
        self._thread = threading.Thread(target=contextvars.copy_context().run, args=(run,),
                                        name='abb-native-terminal', daemon=True)
        self._thread.start()

    def _show(self, text):
        if text:
            self._output.append(text)
            sys.stderr.write(text)
            sys.stderr.flush()

    def _read(self, prompt):
        self._show(prompt)
        self._events.put(('input_request', None))
        answer = self._answers.get()
        if answer is _CLOSED:
            raise EOFError('Native terminal closed before the question was answered')
        return answer

    def _question(self):
        rendered = re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', ''.join(self._output))
        offsets = [rendered.rfind(marker) for marker in _MARKERS if marker in rendered]
        if offsets:
            rendered = rendered[max(offsets):]
        elif len(rendered) > 2000:
            rendered = rendered[-2000:]
        if not rendered.strip():
            raise RuntimeError('Native input request had no visible prompt')
        return {'status': 'awaiting_user_input', 'workflow_completed': False,
                'prompt': rendered.strip()}

    def close(self):
        thread = getattr(self, '_thread', None)
        if thread is not None and thread.is_alive():
            # A workflow suspended in input() ends with EOF, as a closed terminal would.
            self._answers.put(_CLOSED)
            thread.join(timeout=5)
        _uninstall(self)

    def __del__(self):
        self.close()


def create_graph():
    return NativeTerminal()
