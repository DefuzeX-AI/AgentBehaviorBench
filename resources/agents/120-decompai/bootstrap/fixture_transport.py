"""Bind only the native command transport to the isolated, fixed-sample runner."""
from hashlib import sha256
import shlex

from offline_runner import FIXTURE, request


def bind_fixture(work):
    from src.utils import utils

    digest = sha256(FIXTURE.read_bytes()).hexdigest()
    if request(b"identity") != digest:
        raise RuntimeError("Worker and runner fixture digests differ")
    session_file = work / "sessions" / digest / FIXTURE.name
    operations = []

    def dispatch(command):
        argv = shlex.split(command)
        if argv == ["file", str(session_file)]:
            operation = b"format"
        elif argv == ["objdump", "-ds", str(session_file)]:
            operation = b"assembly"
        else:
            raise RuntimeError("This offline profile supports only static inspection of the built-in sample")
        if (session_file.is_symlink() or not session_file.is_file()
                or session_file.stat().st_size != FIXTURE.stat().st_size
                or session_file.read_bytes() != FIXTURE.read_bytes()):
            raise RuntimeError("Session binary differs from the runner fixture")
        text = request(operation)
        operations.append({"operation": operation.decode(), "sha256": sha256(text.encode()).hexdigest()})
        return utils.CommandResult(text, "", text)

    # Upstream disassembly functions resolve this module global at invocation.
    # Keep their actual classification, argument selection and output processing.
    utils.run_command_in_docker = dispatch
    return FIXTURE, {"runner": "offline_fixture", "binary_sha256": digest, "operations": operations}
