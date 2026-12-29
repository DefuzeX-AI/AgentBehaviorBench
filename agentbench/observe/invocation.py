"""Shared live observation lifecycle, independent of runtime and SDK."""
from pathlib import Path
from functools import cached_property
from .store import TraceStore
from .observers import DEFAULT_OBSERVERS


class InvocationObservation:
    def __init__(self, directory, session_id, framework, *, context=None, chat=False):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.store = TraceStore(self.directory / 'framework.jsonl', session_id, source='framework',
                                context=context, chat=chat)
        self.framework = framework

    @cached_property
    def callbacks(self):
        return DEFAULT_OBSERVERS.callbacks(self.framework, self.store)

    def config(self, value=None):
        # Do not deepcopy user callback objects (may own locks/resources).
        config = dict(value or {})
        callbacks = config.get('callbacks')
        if callbacks is None or isinstance(callbacks, (list, tuple)):
            config['callbacks'] = list(callbacks or ()) + self.callbacks
        else:
            callbacks = callbacks.copy()
            for handler in self.callbacks:
                callbacks.add_handler(handler)
            config['callbacks'] = callbacks
        return config
