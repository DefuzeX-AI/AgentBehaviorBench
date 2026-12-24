"""Build an Agent with the current ABB execution package, without host secrets."""
from agentbench.observe.timing import span
from contextlib import contextmanager
from pathlib import Path
import shutil
from .build_paths import build_directory, build_path

from agentbench.runtime.contracts.execution import Deadline, RunControl
from .adapter_build import stage_adapter_dependencies
from .runtime_build import stage_runtime_dependencies
from .source_links import materialize_file_links


HOST_ONLY_UNIT_ENTRIES = frozenset({'ground_truth', 'issues'})
# The services have images of their own; no worker imports them.
HOST_ONLY_PACKAGE_ENTRIES = frozenset({'cli', 'onboarding', '__main__.py', 'services'})


def source_build_ignore(directory, names):
    return [name for name in names if name in {".git", ".venv", "__pycache__", "node_modules", "results", "reports"}
            or name.startswith(".env") or name.endswith((".pyc", ".pem", ".key"))]


def agent_build_ignore(agent_root):
    """Keep host evaluation answers outside builds, preserving nested Agent source."""
    root = build_path(agent_root).resolve()

    def ignore(directory, names):
        excluded = source_build_ignore(directory, names)
        if build_path(directory).resolve() == root:
            # Host-side material beside the Agent: evaluation answers and local
            # issue notes. Neither belongs in an image or in its fingerprint.
            excluded.extend(name for name in names if name in HOST_ONLY_UNIT_ENTRIES)
        return excluded

    return ignore


def runtime_build_ignore(package, profile="unconfigured"):
    """Do not ship host command-line and onboarding tools to worker images.

    Keep shared SDK/harness/observe modules: workers import them too. Excluding
    them only from the fingerprint would silently reuse stale executable code.
    """
    root = Path(package).resolve()
    asset_root = root / "harness/otel/assets"
    asset = {"python-auto": "python", "node-auto": "node", "java-auto": "java", "openclaw": "openclaw"}.get(profile)

    def ignore(directory, names):
        excluded = source_build_ignore(directory, names)
        if Path(directory).resolve() == asset_root:
            excluded.extend(name for name in names if name != asset)
        if Path(directory).resolve() == root:
            excluded.extend(name for name in names if name in HOST_ONLY_PACKAGE_ENTRIES)
        return excluded

    return ignore


@contextmanager
def worker_build_context(config, *, control: RunControl | None = None,
                         deadline: Deadline | None = None):
    if Path(config.build_context).resolve().is_relative_to(Path(config.agent_root).resolve() / 'ground_truth'):
        raise ValueError('Ground truth cannot be an Agent build context')

    def check():
        if control is not None:
            control.check()
        if deadline is not None:
            deadline.check()

    def copy(source, destination):
        check()
        with open(source, "rb") as incoming, open(destination, "wb") as outgoing:
            while block := incoming.read(1024 * 1024):
                check()
                outgoing.write(block)
        shutil.copystat(source, destination)
        return destination

    check()
    with build_directory("abb-worker-build-") as temporary:
        with span('Stage worker build context', kind='preparation'):
            context = build_path(temporary / "context")
            # Preserve links during copying so no outside file is dereferenced. Ignored
            # trees (e.g. a local venv) may contain links but are never included.
            shutil.copytree(build_path(config.build_context), context, ignore=agent_build_ignore(config.agent_root),
                            symlinks=True, copy_function=copy)
            package = Path(__file__).resolve().parents[2]
            shutil.copytree(package, context / ".abb-runtime" / "agentbench",
                            ignore=runtime_build_ignore(package, getattr(getattr(config, "otel", None), "profile", None)),
                            symlinks=True, copy_function=copy)
            materialize_file_links(context, check)
            for path in context.rglob("*"):
                check()
                if path.is_symlink():
                    raise ValueError(f"Worker build context must not contain symlinks: {path.relative_to(context)}")
            dockerfile = context / config.dockerfile.relative_to(config.build_context)
            stage_adapter_dependencies(config, context, dockerfile)
            stage_runtime_dependencies(context, dockerfile)
            from .runtime_build import stage_otel_dependencies
            stage_otel_dependencies(dockerfile, config)
        cli_context = temporary / "context"
        yield cli_context, cli_context / dockerfile.relative_to(context)
