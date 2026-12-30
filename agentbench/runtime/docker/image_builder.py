"""Content-addressed Docker image builds for agents and trusted services."""

from __future__ import annotations

import hashlib
from agentbench.observe.timing import timed
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from agentbench.runtime.contracts.execution import Deadline, RunCancelled, RunControl, RuntimeInfrastructureError
from .build_coordinator import BuildCoordinator
from .build_paths import build_path
from .command import DockerCommandRunner, DockerCommandTimeout
from .image_retention import DEFAULT_KEEP, prune_repository
from . import ownership


class DockerBuildError(RuntimeError):
    """Raised when Docker cannot inspect or build a required image."""


IGNORED_PARTS = {
    ".git",
    ".venv",
    "__pycache__",
    ".pytest_cache",
}


@dataclass(frozen=True, slots=True)
class DockerImageBuilder:
    executable: str = "docker"
    coordinator: BuildCoordinator = field(default_factory=BuildCoordinator)
    control: RunControl | None = None
    command_runner: DockerCommandRunner | None = None
    build_timeout: float = 1800
    environ: Mapping[str, str] | None = None
    # Tags kept per repository once a new one is built; older ones are removed.
    keep_tags: int = DEFAULT_KEEP

    @timed('Resolve image', kind='image')
    def build(
        self,
        *,
        context: Path,
        dockerfile: Path,
        repository: str,
        fingerprint_paths: Sequence[Path] | None = None,
        control: RunControl | None = None,
        deadline: Deadline | None = None,
        log_directory: Path | None = None,
    ) -> str:
        control = control or self.control
        deadline = deadline or Deadline.after(self.build_timeout)
        context = context.resolve()
        dockerfile = dockerfile.resolve()
        selected = None if fingerprint_paths is None else (*fingerprint_paths, dockerfile)
        content_digest = _content_digest(context, fingerprint_paths=selected,
                                         control=control, deadline=deadline)
        # Selecting another Dockerfile from the same context changes the build.
        digest = hashlib.sha256((content_digest + "\0" + str(dockerfile.relative_to(context))).encode()).hexdigest()
        image_repository = f"defuzex-agentbench/{_safe_name(repository)}"
        tag = f"{image_repository}:{digest}"
        commands = self.command_runner or DockerCommandRunner(self.executable, environ=self.environ)

        @timed('Inspect cached image', kind='image')
        def inspect_cached() -> str | None:
            inspected = commands.run(
                ["image", "inspect", "--format", '{{index .Config.Labels "abb.build_fingerprint"}}', tag],
                control=control, deadline=deadline,
            )
            if inspected.returncode != 0:
                return None
            if inspected.stdout.strip() != digest:
                raise DockerBuildError(f"Docker image fingerprint does not match: {tag}")
            return tag

        @timed('Build Docker image', kind='build')
        def build_once() -> str:
            try:
                built = commands.run(
                    ["build", "--tag", tag, "--label", f"abb.build_fingerprint={digest}",
                     "--file", str(dockerfile), str(context)],
                    control=control, deadline=deadline, timeout=self.build_timeout,
                    log_directory=log_directory,
                )
            except DockerCommandTimeout as exc:
                raise RuntimeInfrastructureError(
                    f"Docker build for {tag} exceeded its {self.build_timeout:g} s build budget "
                    "(raise ABB_RUNTIME_BUILD_TIMEOUT_SEC / ABB_RUNTIME_PREPARATION_TIMEOUT_SEC); "
                    "daemon build state is unknown"
                ) from exc
            except RunCancelled as exc:
                raise RuntimeInfrastructureError(
                    f"Docker build client interrupted for {tag}; daemon build state is unknown"
                ) from exc
            if built.returncode != 0:
                detail = (built.stderr or built.stdout).strip()
                raise DockerBuildError(f"Docker image build failed: {detail}")
            try:
                # The new tag supersedes the older ones of this repository.
                prune_repository(commands, image_repository, keep=self.keep_tags, protected=(tag,))
            except Exception:  # noqa: BLE001 - retention never fails a build
                pass
            return tag

        resolved = self.coordinator.resolve(
            (self.executable, tag), inspect_cached=inspect_cached, build_once=build_once,
            control=control, deadline=deadline,
        )
        try:
            # Another process must not prune an image this one is about to run.
            ownership.claim_image(resolved)
        except OSError:
            pass
        return resolved


@timed('Fingerprint build files', kind='preparation')
def _content_digest(
    root: Path, *, fingerprint_paths: Sequence[Path] | None = None,
    control: RunControl | None = None, deadline: Deadline | None = None,
) -> str:
    root = build_path(root).resolve()
    digest = hashlib.sha256()
    candidates: set[Path] = set()
    for selected in fingerprint_paths or (root,):
        selected = build_path(selected).resolve()
        if not selected.is_relative_to(root.resolve()):
            raise DockerBuildError(f"Fingerprint path escapes build context: {selected}")
        if selected.is_file():
            candidates.add(selected)
        elif selected.is_dir():
            for path in selected.rglob("*"):
                _check(control, deadline)
                if path.is_file():
                    candidates.add(path)

    files = sorted(
        path
        for path in candidates
        if path.is_file()
        and not any(part in IGNORED_PARTS or part.endswith(".egg-info") for part in path.parts)
        and path.name != ".env"
    )
    for path in files:
        _check(control, deadline)
        if not path.resolve().is_relative_to(root):
            raise DockerBuildError(f"Fingerprint path escapes build context: {path}")
        relative = path.relative_to(root).as_posix().encode("utf-8")
        digest.update(len(relative).to_bytes(4, "big"))
        digest.update(relative)
        digest.update(path.stat().st_size.to_bytes(8, "big"))
        with path.open("rb") as stream:
            while block := stream.read(1024 * 1024):
                _check(control, deadline)
                digest.update(block)
    return digest.hexdigest()


def _check(control: RunControl | None, deadline: Deadline | None) -> None:
    if control is not None:
        control.check()
    if deadline is not None:
        deadline.check()


def _safe_name(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9._-]+", "-", value.lower()).strip("-._")
    return normalized or "agent"
