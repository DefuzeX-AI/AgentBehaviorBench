"""Stage trusted replay helpers in the existing read-only chat input mount."""
from hashlib import sha256
from pathlib import Path

from . import open_deepthink


_ADAPTERS = {"open-deepthink": open_deepthink}


def prepare_worker(provider, inputs, argv):
    module = _ADAPTERS.get(provider.case.agent)
    if module is None:
        return argv
    script = Path(module.__file__)
    code = script.read_bytes()
    (inputs / script.name).write_bytes(code)
    provider.runtime_adapter = module.Adapter(provider.case.root, inputs)
    provider.runtime_info = {"name": script.stem, "sha256": sha256(code).hexdigest()}
    # chat_argv supplies [python, ..., -m, worker_module].
    return [*argv[:-2], f"/run/abb-input/{script.name}", argv[-1]]
