"""Local Docker runtime with transparent model traffic interception."""

from __future__ import annotations

import json
from agentbench.observe.timing import span, timed
import math
import os
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from uuid import uuid4

from agentbench.adapter import AgentDescriptor
from agentbench.runtime.agentcontainer import AgentContainerConfig
from agentbench.runtime.contracts import (
    EnvironmentSecretResolver,
    RuntimeSession,
    SecretResolver,
)
from agentbench.runtime.contracts.execution import (
    Deadline, DockerCleanupError, RunControl, RuntimeInfrastructureError, RuntimeLimits,
)
from agentbench.runtime.interception import (
    DEFAULT_TRACE_MAX_BYTES,
    InterceptionConfig,
    InterceptionTraceState,
    InterceptorImageProvider,
    ModelTargetProvider,
    NullTraceSink,
    RunningModelInterceptor,
    TraceEvent,
    TraceSink,
    get_trust_plugin,
)

from .image_builder import DockerImageBuilder
from .build_coordinator import BuildCoordinator
from .command import DockerCommandRunner, DockerCommandTimeout
from .egress_observer import (
    EGRESS_PREFIX,
    EgressObserverPolicy,
    LocalEgressObserverImageProvider,
    RunningEgressObserver,
    default_egress_observer_image_provider,
    observer_configuration,
)
from .interceptor_image import LocalInterceptorImageProvider, default_interceptor_image_provider
from .interceptor_policy import InterceptorPolicy
from .policy import DockerPolicy, EgressSettings, with_resource_limits
from .session import DockerSession
from .network_pool import NetworkPool
from .resources import ResourceRegistry
from . import ownership, reaper
from .copy_in import copy_into
from .worker_build import worker_build_context


class DockerRuntimeError(RuntimeError):
    """Raised when an isolated Docker session cannot be started."""


class DockerNetworkCapacityError(DockerRuntimeError):
    """No network was allocated; preparation can wait without executing an Agent."""
    code = 'docker_network_capacity'
    recovery = {'action': 'replay_case', 'automatic': True, 'phase': 'preparation',
                'reason': 'Docker network allocation failed before any Agent execution'}


class DockerUnavailableError(DockerRuntimeError, RuntimeInfrastructureError):
    """A shared Docker daemon failure must stop further Suite dispatch."""


class DockerRuntime:
    # A removal interrupted once (a busy daemon, a killed client) is retried
    # before the resource is reported as left behind.
    cleanup_attempts = 3
    cleanup_retry_seconds = 0.5

    def __init__(
        self,
        *,
        executable: str = "docker",
        environ: Mapping[str, str] | None = None,
        secret_resolver: SecretResolver | None = None,
        policy: DockerPolicy | None = None,
        interceptor_policy: InterceptorPolicy | None = None,
        interceptor_image_provider: InterceptorImageProvider | None = None,
        model_provider: ModelTargetProvider | None = None,
        trace_sink: TraceSink | None = None,
        trace_max_bytes: int = DEFAULT_TRACE_MAX_BYTES,
        artifact_root: Path | None = None,
        timeout_sec: float | None = None,
        run_id: str | None = None,
        control: RunControl | None = None,
        build_coordinator: BuildCoordinator | None = None,
        identity: Mapping[str, object] | None = None,
        resource_registry: ResourceRegistry | None = None,
        limits: RuntimeLimits | None = None,
        command_environ: Mapping[str, str] | None = None,
        egress_observer_image_provider: InterceptorImageProvider | None = None,
        egress_sink: TraceSink | None = None,
        network_pool: NetworkPool | None = None,
    ) -> None:
        if trace_max_bytes < 1024:
            raise ValueError("trace_max_bytes must be at least 1024")
        if timeout_sec is not None and (isinstance(timeout_sec, bool) or not math.isfinite(timeout_sec) or timeout_sec <= 0):
            raise ValueError("timeout_sec must be finite and positive")
        self._executable = executable
        self._environ = dict(os.environ if environ is None else environ)
        self.control = control or RunControl()
        self.identity = dict(identity or {})
        self._limits = limits or RuntimeLimits.from_environment(self._environ)
        self._resources = resource_registry or ResourceRegistry()
        self._uncertain_resources: set[tuple[str, str]] = set()
        self._network_pool = network_pool
        client_environment = dict(os.environ if command_environ is None else command_environ)
        client_environment.update(self._environ)
        self._commands = DockerCommandRunner(executable, environ=client_environment)
        self._secret_resolver = secret_resolver or EnvironmentSecretResolver(
            self._environ
        )
        self._policy = policy or DockerPolicy()
        self._interceptor_policy = (
            interceptor_policy or InterceptorPolicy.from_environment(self._environ)
        )
        self._images = DockerImageBuilder(
            executable, coordinator=build_coordinator or BuildCoordinator(),
            control=self.control, command_runner=self._commands,
            build_timeout=self._limits.build_seconds,
        )
        self._interceptor_images = (
            interceptor_image_provider
            or default_interceptor_image_provider(self._images, self._environ)
        )
        # A wrapping policy (e.g. KUMA's EvaluationPolicy) may not carry egress settings.
        self._egress = EgressSettings.from_environment(self._environ, getattr(self._policy, "egress", None))
        self._egress_observer_images = (
            egress_observer_image_provider
            or default_egress_observer_image_provider(self._images, self._environ)
        )
        self._egress_sink = egress_sink
        self._model_provider = model_provider
        self._trace_sink = trace_sink or NullTraceSink()
        self._trace_max_bytes = trace_max_bytes
        self.artifact_root = artifact_root
        self._timeout_override = timeout_sec
        self.run_id = run_id

    def invocation_timeout(self, agent):
        return self._timeout_override or AgentContainerConfig.from_agent_dir(
            agent.path, secret_resolver=self._secret_resolver, environ=self._environ,
            model_provider=self._model_provider).timeout_sec

    @timed('Prepare Docker session', kind='preparation')
    def start(self, agent: AgentDescriptor, *, invocation=None, argv=None, exclude_environment=(),
              preparation_deadline: Deadline | None = None, before_start=None) -> RuntimeSession:
        """Build, create and start the Agent container and return its session.

        ``before_start(commands, container)``, when given, runs once the Agent
        container exists and before it starts; chat uses it to place files the
        Agent must find at launch. Its failure removes the container like any
        other partial startup.
        """
        # Check cancellation, the preparation deadline, and Docker availability first.
        self.control.check()
        preparation = preparation_deadline or Deadline.after(self._limits.preparation_seconds)
        preparation.check()
        self._check_available(deadline=preparation)
        # Clear what an earlier process could not remove, before adding more.
        reaper.reap_once(self._commands)
        # Load the Agent container and network-interception configuration.
        config = AgentContainerConfig.from_agent_dir(
            agent.path,
            secret_resolver=self._secret_resolver,
            environ=self._environ,
            model_provider=self._model_provider,
        )
        weights = None
        if config.resources.model_cache:
            weights = _model_cache_mount(config.agent_id, optional=config.resources.gpus == 0)
        interception = InterceptionConfig.from_agent_dir(agent.path)
        from agentbench.runtime.interception.native_model import bind_model_routes
        interception = bind_model_routes(interception, config.model_target, config.model_metadata_paths)
        if getattr(self._trace_sink, "replay_enabled", False) is True:
            if (interception is None or interception.mode != "replace"
                    or not isinstance(self._interceptor_images, LocalInterceptorImageProvider)):
                raise ValueError("Replay requires replacement routing and a local replay-capable interceptor")
        if interception is not None and interception.mode == 'replace':
            # Validate the model service and credentials before enabling interception.
            from agentbench.runtime.interception.target_routing import resolve_target_routing
            plan = resolve_target_routing(self._environ, config.replacement_model_provider)
            for target in plan.targets.values():
                self._secret_resolver.require(target.credential_env)
        frozen = getattr(agent, "worker_image", None)
        if frozen and invocation is not None:
            image = frozen
            self._require_non_root_image(image, deadline=preparation)
        elif invocation is not None:
            # Jobs with input/output directories use the staged worker build context.
            with worker_build_context(config, control=self.control, deadline=preparation) as (context, dockerfile):
                image = self._images.build(context=context, dockerfile=dockerfile, repository=config.agent_id,
                                           deadline=preparation, log_directory=self._build_logs())
            self._require_non_root_image(image, deadline=preparation)
        else:
            # A regular launch uses the Agent's own build context and Dockerfile.
            image = self._images.build(
                context=config.build_context,
                dockerfile=config.dockerfile,
                repository=config.agent_id,
                deadline=preparation,
                log_directory=self._build_logs(),
            )

        self.control.check()


        owned = getattr(self._policy, 'owned_directories', None)
        if owned is not None:
            from .mount_permissions import prepare_mounts
            shared = getattr(self._policy, 'shared_directories', lambda: ())()
            prepare_mounts(self, image, owned(), preparation, shared=shared)
        # Use unique container and network names to isolate concurrent jobs.
        suffix = uuid4().hex
        network_name = f"defuzex-{suffix}-egress"
        agent_name = f"defuzex-{suffix}-agent"
        interceptor: RunningModelInterceptor | None = None
        egress_observer: RunningEgressObserver | None = None
        trace_state: InterceptionTraceState | None = None
        planned_network = False
        pooled_network = False
        internal_network = interception is None
        planned_agent = False
        runner_name = f"defuzex-{suffix}-offline-runner"
        planned_runner = False
        process: subprocess.Popen[str] | None = None
        session: DockerSession | None = None
        cleanup_lock = threading.Lock()
        cleaned = False
        cleanup_error: DockerCleanupError | None = None

        def cleanup() -> None:
            # Define cleanup once so every exit path releases the same resources.
            nonlocal cleaned, cleanup_error
            with cleanup_lock:
                # Prevent multiple exit paths from cleaning the same resources twice.
                if cleaned:
                    if cleanup_error is not None:
                        raise cleanup_error
                    return
                cleaned = True

                def remove_agent(deadline: Deadline, first: bool) -> None:
                    # Stop the Agent gracefully before removing its container.
                    if first and process is not None and process.poll() is None and not self.control.forced:
                        try:
                            self._commands.run(["container", "stop", "--time", "5", agent_name],
                                               cleanup=True, timeout=7, deadline=deadline)
                        except Exception:
                            pass  # Force removal below is authoritative.
                    self._remove_resource("container", agent_name, deadline=deadline)

                def remove_runner(deadline: Deadline, first: bool) -> None:
                    self._remove_resource("container", runner_name, deadline=deadline)

                def fail_trace(deadline: Deadline, first: bool) -> None:
                    if self.control.cancelled and trace_state is not None:
                        trace_state.fail()

                def remove_interceptor(deadline: Deadline, first: bool) -> None:
                    # Stop the network interceptor after the Agent exits. Its own
                    # close is single-use, so a retry removes the container directly.
                    if first:
                        interceptor.close(deadline=deadline)
                    else:
                        self._remove_resource("container", interceptor.container_name, deadline=deadline)

                def remove_observer(deadline: Deadline, first: bool) -> None:
                    # Nothing can reach the observer once the interceptor is gone.
                    egress_observer.close(deadline=deadline)

                def remove_network(deadline: Deadline, first: bool) -> None:
                    # Remove the Docker network created for this job last.
                    self._remove_resource("network", network_name, deadline=deadline)

                pending = [step for wanted, step in (
                    (planned_agent, remove_agent), (planned_runner, remove_runner), (True, fail_trace),
                    (interceptor is not None, remove_interceptor),
                    (egress_observer is not None, remove_observer),
                    (planned_network, remove_network)) if wanted]
                errors: list[str] = []
                for attempt in range(self.cleanup_attempts):
                    if attempt:
                        time.sleep(self.cleanup_retry_seconds)
                    errors, failed = [], []
                    for step in pending:
                        # Each resource has its own budget: a slow removal must not
                        # leave the resources after it without any time at all.
                        try:
                            step(Deadline.after(self._limits.cleanup_seconds), attempt == 0)
                        except Exception as exc:
                            errors.append(str(exc))
                            failed.append(step)
                    pending = failed
                    if not pending:
                        break
                if pooled_network and not errors:
                    # Every container on it is gone; hand it to the next Case.
                    self._network_pool.release(network_name, internal_network)
                elif pooled_network:
                    # A container may still be attached; never reuse this network.
                    self._network_pool.discard(network_name)
                    try:
                        self._remove_resource("network", network_name,
                                              deadline=Deadline.after(self._limits.cleanup_seconds))
                    except Exception as exc:
                        errors.append(str(exc))
                if errors:
                    cleanup_error = DockerCleanupError("; ".join(errors))
                    raise cleanup_error

        try:
            agent_environment = dict(config.environment)
            network_arguments: list[str]
            if interception is not None:
                # The interception path records trace state and creates an isolated network.
                trace_state = InterceptionTraceState()
                self._require_non_root_image(image, deadline=preparation)
                if self._network_pool is not None:
                    network_name = self._lease_network(internal=False, deadline=preparation)
                    pooled_network = True
                else:
                    self._plan_resource("network", network_name, "network", suffix)
                    planned_network = True
                    self._create_resource("network", network_name,
                                          ["network", "create", *self._labels("network", suffix), network_name],
                                          deadline=preparation)
                if self._egress.uses_observer:
                    # Non-model traffic goes to its own service and event stream.
                    egress_observer = self._start_egress_observer(
                        agent_id=config.agent_id, suffix=suffix,
                        network_name=network_name, deadline=preparation)
                # Start the interceptor before routing Agent traffic through it.
                interceptor, token_environment = self._start_interceptor(
                    agent_id=config.agent_id,
                    interception=interception,
                    model_provider=config.replacement_model_provider,
                    suffix=suffix,
                    network_name=network_name,
                    trace_state=trace_state,
                    deadline=preparation,
                    egress_proxy=(
                        (egress_observer.container_name, egress_observer.port)
                        if egress_observer is not None else None
                    ),
                )
                agent_environment.update(interception.environment)
                agent_environment.update(token_environment)
                # Configure certificate trust for HTTPS traffic through the interceptor.
                certificate_target = "/run/defuzex-ca/ca.pem"
                agent_environment.update(
                    get_trust_plugin(interception.trust_plugin).agent_environment(
                        certificate_target
                    )
                )
                # The Agent shares the interceptor's network namespace.
                network_arguments = [
                    "--network",
                    f"container:{interceptor.container_name}",
                ]
            else:
                # Without interception, create an internal network with no direct egress.
                if self._network_pool is not None:
                    network_name = self._lease_network(internal=True, deadline=preparation)
                    pooled_network = True
                else:
                    self._plan_resource("network", network_name, "network", suffix)
                    planned_network = True
                    self._create_resource("network", network_name,
                                          ["network", "create", "--internal", *self._labels("network", suffix), network_name],
                                          deadline=preparation)
                network_arguments = ["--network", network_name]

            # Assemble docker-create arguments without starting the Agent yet.
            command = [
                "create",
                "--init",
                "--name",
                agent_name,
                *self._labels("agent", suffix),
                *network_arguments,
                "--workdir",
                config.workdir,
                # An Agent's declared CPU, memory and process limits replace the policy's.
                *with_resource_limits(
                    self._policy.run_arguments(), config.resources,
                    nvidia_cdi=config.resources.gpus == 1 and self._has_nvidia_cdi(preparation),
                ),
            ]
            if config.resources.offline_runner:
                self._require_non_root_image(image, deadline=preparation)
                self._plan_resource("container", runner_name, "offline-runner", suffix)
                planned_runner = True
                self._start_offline_runner(runner_name, suffix, image, preparation)
                command.extend(("--volumes-from", runner_name + ":ro"))
                agent_environment["ABB_OFFLINE_RUNNER"] = "1"
            if weights is not None:
                command.extend(("--mount", weights))
            if interceptor is not None:
                # Mount the interceptor certificate into the Agent container.
                command.extend(
                    (
                        "--mount",
                        _bind_mount(
                            interceptor.ca_certificate,
                            "/run/defuzex-ca/ca.pem",
                        ),
                    )
                )
            if invocation is not None:
                # Mount the host input directory and writable artifact directory for the worker.
                inputs, outputs = invocation
                _share_input_mount(inputs)
                command.extend(("--mount", _bind_mount(inputs, "/run/abb-input")))
                # Persist artifacts separately from the container's writable layer.
                command.extend(("--mount", f"type=bind,source={outputs},target=/run/abb-output"))
                from .environment import describe_environment
                from agentbench.runtime.contracts.environment import ENVIRONMENT_FILE
                from agentbench.observe.store import atomic_json
                environment = describe_environment(
                    command, workdir=config.workdir, egress=self._egress, interception=interception,
                    timeout=self._timeout_override or config.timeout_sec)
                atomic_json(inputs / ENVIRONMENT_FILE, environment.as_dict())
                (inputs / ENVIRONMENT_FILE).chmod(0o644)
            # Disable Python bytecode caches and flush logs promptly.
            agent_environment.update(
                PYTHONDONTWRITEBYTECODE="1",
                PYTHONUNBUFFERED="1",
            )
            # Add environment variables, image, and launch command to the container arguments.
            for key, value in sorted(agent_environment.items()):
                if key in exclude_environment:
                    continue
                command.extend(("--env", f"{key}={value}"))
            command.extend((image, *(config.argv if argv is None else argv)))

            # Register and create the Agent container so failures can clean it up reliably.
            self._plan_resource("container", agent_name, "agent", suffix)
            planned_agent = True
            with span("Create Agent container", kind="preparation"):
                self._create_resource("container", agent_name, command, deadline=preparation)
            preparation.check()
            if before_start is not None:
                with span("Place files before start", kind="preparation"):
                    before_start(self._commands, agent_name)
                preparation.check()
            
            # Start the Agent container and capture stdout and stderr.
            # For KUMA evaluations, config.argv starts the KUMA worker, which selects
            # Case generation or Case execution from its settings.
            process = self._commands.start(
                ["start", "--attach", agent_name], control=self.control,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )

            # Wrap the process in a session used for waiting, trace validation, and cleanup.
            session = DockerSession(
                process,
                close_callback=cleanup,
                control=self.control,
                default_timeout=self._timeout_override or config.timeout_sec,
                runtime_error_checker=trace_state.check_persistence if trace_state is not None else None,
                copy_in=lambda source, directory=None, *, name=agent_name: copy_into(
                    self._commands, name, source, directory=directory),
                trace_checkpoint=(
                    trace_state.checkpoint
                    if interception is not None
                    else None
                ),
                trace_validator=(
                    self._trace_validation_callback(trace_state)
                    if interception is not None
                    else None
                ),
            )
            session.worker_container = agent_name
            self.control.check()
            return session
        except BaseException as original:
            # A partial startup must still release containers, interceptors, and networks.
            try:
                if session is not None:
                    session.close()
                else:
                    cleanup()
            except DockerCleanupError as exc:
                raise exc from original
            finally:
                if process is not None and session is None:
                    DockerCommandRunner.terminate(process)
            raise

    @timed('Start model interceptor', kind='preparation')
    def _start_interceptor(
        self,
        *,
        agent_id: str,
        interception: InterceptionConfig,
        suffix: str,
        network_name: str,
        trace_state: InterceptionTraceState,
        deadline: Deadline | None = None,
        egress_proxy: tuple[str, int] | None = None,
        model_provider: ModelTargetProvider | None = None,
    ) -> tuple[RunningModelInterceptor, dict[str, str]]:
        if deadline is not None:
            deadline.check()
        if isinstance(self._interceptor_images, LocalInterceptorImageProvider):
            image = self._interceptor_images.resolve_image(deadline=deadline, log_directory=self._build_logs())
        else:
            image = self._interceptor_images.resolve_image()
        # Explicit/static images must already be available; hidden Docker pulls
        # inside run would escape the single build preparation policy.
        self._run("image", "inspect", image, deadline=deadline)
        container_name = f"defuzex-{suffix}-interceptor"
        # The owner ID lets the reaper remove this directory if the process dies.
        secret_dir = Path(tempfile.mkdtemp(prefix=f"{reaper.SECRET_PREFIX}{ownership.current_owner()}-"))
        config_file = secret_dir / "interceptor_config.json"
        ca_dir = secret_dir / "ca"
        ca_certificate = ca_dir / "mitmproxy-ca-cert.pem"
        planned = False
        log_process = None
        trace_reader = None
        try:
            ca_dir.mkdir()
            from agentbench.runtime.interception.service_config import prepare_service_config
            service_data, token_environment = prepare_service_config(
                interception, agent_id=agent_id, max_trace_bytes=self._trace_max_bytes,
                secret_dir=secret_dir, secret_resolver=self._secret_resolver,
                environ=self._environ, model_provider=model_provider or self._model_provider, egress_proxy=egress_proxy)
            config_file.write_text(json.dumps(service_data, ensure_ascii=False), encoding='utf-8')

            command = [
                "run",
                "--detach",
                "--init",
                "--name",
                container_name,
                *self._labels("interceptor", suffix),
                "--network",
                network_name,
                *self._interceptor_policy.run_arguments(),
                "--mount",
                _bind_mount(config_file, "/run/secrets/interceptor_config"),
            ]
            if getattr(self._trace_sink, "client_capture", False) is True:
                command.extend(("-e", "ABB_CLIENT_CAPTURE=1"))
                set_directory = getattr(self._trace_sink, "set_capture_directory", None)
                if callable(set_directory):
                    # Only the host writes per-call signals. The Agent shares the
                    # network namespace, but never sees this interceptor mount.
                    directory = secret_dir / "capture"
                    directory.mkdir(mode=0o755)
                    set_directory(directory)
                    if getattr(self._trace_sink, "replay_enabled", False) is True:
                        command.extend(("-e", "ABB_LOCAL_REPLAY=1"))
                    target = "/run/abb-capture"
                    command.extend((
                        "--mount", _bind_mount(directory, target),
                        "-e", f"ABB_CAPTURE_GATE_DIR={target}",
                    ))
            # An Agent may explicitly route a private host-side tool service via
            # Docker's host-gateway alias. The declaration is opt-in and still
            # passes through the normal narrow tool-route policy.
            if any(
                host.lower() == "host.docker.internal"
                for route in interception.tool_routes
                for host in route.host_patterns
            ):
                command.extend(("--add-host", "host.docker.internal:host-gateway"))
            for path in sorted(secret_dir.glob("*.token")) + sorted(
                secret_dir.glob("*.secret")
            ):
                command.extend(
                    ("--mount", _bind_mount(path, f"/run/secrets/{path.name}"))
                )
            command.append(image)
            self._plan_resource("container", container_name, "interceptor", suffix)
            planned = True
            self._create_resource("container", container_name, command, deadline=deadline)
            self._wait_for_interceptor(container_name, ca_certificate, deadline=deadline)
            if not ca_certificate.is_file():
                raise DockerRuntimeError("Model interceptor CA was not exported")
            log_process, trace_reader = self._follow_trace(container_name, trace_state)
            self.control.check()
        except BaseException as original:
            try:
                if planned:
                    self._remove_resource("container", container_name)
            except DockerCleanupError as exc:
                raise exc from original
            finally:
                if log_process is not None:
                    DockerCommandRunner.terminate(log_process)
                if trace_reader is not None:
                    trace_reader.join(timeout=2)
                shutil.rmtree(secret_dir, ignore_errors=True)
            raise

        def close_interceptor(deadline: Deadline | None = None) -> None:
            try:
                if not self.control.forced:
                    try:
                        self._commands.run(["container", "stop", "--time", "2", container_name],
                                           cleanup=True, timeout=4, deadline=deadline)
                    except Exception:
                        pass  # The removal command determines cleanup success.
                self._remove_resource("container", container_name, deadline=deadline)
            finally:
                shutil.rmtree(secret_dir, ignore_errors=True)

        return (
            RunningModelInterceptor(
                container_name=container_name,
                ca_certificate=ca_certificate,
                _close_callback=close_interceptor,
                _log_process=log_process,
                _trace_reader=trace_reader,
                _close_with_deadline=close_interceptor,
            ),
            token_environment,
        )

    @timed('Start egress observer', kind='preparation')
    def _start_egress_observer(
        self, *, agent_id: str, suffix: str, network_name: str, deadline: Deadline | None = None,
    ) -> RunningEgressObserver:
        if deadline is not None:
            deadline.check()
        if isinstance(self._egress_observer_images, LocalEgressObserverImageProvider):
            image = self._egress_observer_images.resolve_image(deadline=deadline, log_directory=self._build_logs())
        else:
            image = self._egress_observer_images.resolve_image()
        self._run("image", "inspect", image, deadline=deadline)
        container_name = f"defuzex-{suffix}-egress-observer"
        policy = EgressObserverPolicy(dns_servers=getattr(self._interceptor_policy, "dns_servers", ()))
        command = [
            "run", "--detach", "--init", "--name", container_name,
            *self._labels("egress-observer", suffix),
            "--network", network_name,
            *policy.run_arguments(),
            "--env", "ABB_EGRESS_CONFIG=" + observer_configuration(agent_id, self._egress),
            image,
        ]
        planned = False
        log_process = reader = None
        try:
            self._plan_resource("container", container_name, "egress-observer", suffix)
            planned = True
            self._create_resource("container", container_name, command, deadline=deadline)
            self._wait_for_egress_observer(container_name, deadline=deadline)
            log_process, reader = self._follow_egress(container_name)
        except BaseException as original:
            try:
                if planned:
                    self._remove_resource("container", container_name)
            except DockerCleanupError as exc:
                raise exc from original
            finally:
                if log_process is not None:
                    DockerCommandRunner.terminate(log_process)
            raise

        def close(deadline: Deadline | None = None) -> None:
            try:
                self._remove_resource("container", container_name, deadline=deadline)
            finally:
                DockerCommandRunner.terminate(log_process)
                reader.join(timeout=2)

        return RunningEgressObserver(container_name=container_name, _close=close)

    def _wait_for_egress_observer(self, container_name: str, *, deadline: Deadline | None = None) -> None:
        startup = Deadline.after(self._limits.startup_seconds)
        deadline = startup if deadline is None else Deadline(min(startup.expires_at, deadline.expires_at))
        while deadline.remaining():
            self.control.check()
            logs = self._run_quiet("logs", container_name, capture=True, deadline=deadline)
            if logs is not None and '"event": "egress_ready"' in logs.stdout:
                return
            state = self._run_quiet("inspect", "--format", "{{.State.Running}}", container_name,
                                    capture=True, deadline=deadline)
            if state is not None and state.stdout.strip() == "false":
                detail = ((logs.stdout + logs.stderr).strip() if logs is not None else "")[-2000:]
                raise DockerRuntimeError(f"Egress observer stopped during startup{': ' + detail if detail else ''}")
            self.control.wait(min(0.25, deadline.remaining()))
        raise DockerRuntimeError("Egress observer did not become ready within its startup budget")

    def _egress_event_sink(self) -> TraceSink:
        if self._egress_sink is not None:
            return self._egress_sink
        if self.artifact_root is None:
            return NullTraceSink()
        from agentbench.observe.store import TraceStore
        # Kept beside network.jsonl, never mixed into it: model and non-model
        # traffic are accounted for separately.
        self._egress_sink = TraceStore(self.artifact_root / "egress.jsonl",
                                       self.run_id or self.artifact_root.name, source="egress-observer",
                                       context=self.identity, environ=self._environ)
        return self._egress_sink

    def _follow_egress(self, container_name: str) -> tuple[subprocess.Popen[str], threading.Thread]:
        sink = self._egress_event_sink()
        process = self._commands.start(
            ["logs", "--follow", container_name], control=self.control,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
        )
        if process.stdout is None:  # pragma: no cover - subprocess contract
            raise DockerRuntimeError("Docker egress stream was not created")

        def consume() -> None:
            assert process.stdout is not None
            try:
                for line in process.stdout:
                    event = TraceEvent.from_log_line(line.rstrip("\r\n"), prefix=EGRESS_PREFIX)
                    if event is not None:
                        # Egress is behavior evidence only; it never gates model trace acceptance.
                        sink.emit(event)
            except Exception as exc:
                # Losing egress records must not reject the Case (#137), but the gap
                # is recorded next to the model trace so nobody reads it as "no egress".
                try:
                    self._trace_sink.emit(TraceEvent("egress_capture_failed", {"error": type(exc).__name__}))
                except Exception:
                    pass
            finally:
                process.stdout.close()

        reader = threading.Thread(target=consume, daemon=True, name=f"{container_name}-egress")
        reader.start()
        return process, reader

    def _follow_trace(
        self, container_name: str, trace_state: InterceptionTraceState
    ) -> tuple[subprocess.Popen[str], threading.Thread]:
        process = self._commands.start(
            ["logs", "--follow", container_name], control=self.control,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        if process.stdout is None:  # pragma: no cover - subprocess contract
            raise DockerRuntimeError("Docker trace stream was not created")

        def consume() -> None:
            assert process.stdout is not None
            try:
                for line in process.stdout:
                    event = TraceEvent.from_log_line(line.rstrip("\r\n"))
                    if event is not None:
                        # A pair is complete only after its full event is saved.
                        self._trace_sink.emit(event)
                        trace_state.emit(event)
            except Exception as exc:
                trace_state.fail(exc)
            finally:
                process.stdout.close()

        reader = threading.Thread(
            target=consume,
            daemon=True,
            name=f"{container_name}-trace",
        )
        reader.start()
        return process, reader

    def _trace_validation_callback(
        self,
        trace_state: InterceptionTraceState,
    ) -> Callable[[object], None]:
        def validate_trace(value: object) -> None:
            # The session API supplies a checkpoint, but zero new model calls
            # is valid (cached answers, input rejection or deterministic work).
            # Always drain and validate the calls that were actually observed.
            if not trace_state.wait_for_idle(control=self.control):
                if trace_state.operation_failure:
                    raise DockerRuntimeError('Required Agent network operation failed: ' + trace_state.diagnostic())
                raise DockerRuntimeError("Model trace is incomplete: " + trace_state.diagnostic())

        return validate_trace

    def _wait_for_interceptor(
        self, container_name: str, ca_certificate: Path, *, deadline: Deadline | None = None,
    ) -> None:
        startup = Deadline.after(self._limits.startup_seconds)
        deadline = startup if deadline is None else Deadline(min(startup.expires_at, deadline.expires_at))
        while deadline.remaining():
            self.control.check()
            logs = self._run_quiet("logs", container_name, capture=True, deadline=deadline)
            if (
                logs is not None
                and '"event": "interceptor_ready"' in logs.stdout
            ):
                self._export_ca(container_name, ca_certificate, deadline=deadline)
                return
            state = self._run_quiet(
                "inspect",
                "--format",
                "{{.State.Running}}",
                container_name,
                capture=True,
                deadline=deadline,
            )
            if state is not None and state.stdout.strip() == "false":
                detail = logs.stdout.strip() if logs is not None else ""
                raise DockerRuntimeError(
                    f"Model interceptor stopped during startup{': ' + detail if detail else ''}"
                )
            self.control.wait(min(0.25, deadline.remaining()))
        raise DockerRuntimeError(
            "Model interceptor did not become ready within its startup budget"
        )

    def _export_ca(self, container_name: str, destination: Path, *, deadline: Deadline | None = None) -> None:
        """Copy only the public CA; private key stays in interceptor tmpfs."""
        import ssl
        # Docker's archive/cp endpoint cannot reliably read a live tmpfs mount.
        # Read the single public PEM through exec; never export the CA directory.
        pem = self._run("exec", container_name, "cat", "/run/defuzex/ca/mitmproxy-ca-cert.pem", deadline=deadline).stdout
        if "PRIVATE KEY" in pem or "-----BEGIN CERTIFICATE-----" not in pem:
            raise DockerRuntimeError("Invalid interceptor public CA export")
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=pem)
        stream = tempfile.NamedTemporaryFile(mode="w", encoding="ascii", dir=destination.parent, delete=False)
        owned = Path(stream.name)
        try:
            with stream:
                stream.write(pem)
            # Windows cannot replace or remove a file while this handle is open.
            owned.chmod(0o644)
            owned.replace(destination)
        finally:
            owned.unlink(missing_ok=True)

    def _start_offline_runner(self, name, suffix, image, deadline):
        """Share only a fresh Unix-socket volume. No host paths, secrets or network."""
        volumes = self._run("image", "inspect", "--format", "{{json .Config.Volumes}}",
                            image, deadline=deadline).stdout.strip()
        if volumes not in ("null", "{}"):
            raise DockerRuntimeError("Offline runner image must not declare additional volumes")
        arguments = [
            "create", "--init", "--name", name, *self._labels("offline-runner", suffix),
            "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--memory=256m", "--cpus=1", "--pids-limit=64",
            "--mount", "type=volume,target=/run/abb-runner",
            "--entrypoint", "python", image, "-I", "-B", "/opt/agent/bootstrap/offline_runner.py",
        ]
        self._create_resource("container", name, arguments, deadline=deadline)
        self._run("start", name, deadline=deadline)
        self._run("exec", name, "python", "-I", "-B", "/opt/agent/bootstrap/offline_runner.py",
                  "--check", deadline=deadline)

    def _has_nvidia_cdi(self, deadline: Deadline | None) -> bool:
        # Some engines route an unqualified GPU request to the wrong vendor.
        # Older Docker versions lack DiscoveredDevices and use --gpus as before.
        result = self._run_quiet(
            "info", "--format", "{{range .DiscoveredDevices}}{{println .Source .ID}}{{end}}",
            capture=True, deadline=deadline,
        )
        return (result is not None and result.returncode == 0
                and "cdi nvidia.com/gpu=0" in result.stdout.splitlines())

    def _require_non_root_image(self, image: str, *, deadline: Deadline | None = None) -> None:
        result = self._run(
            "image", "inspect", "--format", "{{.Config.User}}", image, deadline=deadline,
        )
        user = result.stdout.strip()
        if not user or user in {"0", "root", "0:0", "root:root"}:
            raise DockerRuntimeError(
                "Transparent interception requires an Agent image with a non-root USER"
            )

    @timed('Lease Case network', kind='preparation')
    def _lease_network(self, *, internal: bool, deadline: Deadline | None) -> str:
        """Take an empty Suite pool network for this Case, creating one only when none is free."""
        pool = self._network_pool
        while (name := pool.take(internal)) is not None:
            inspected = self._run_quiet("network", "inspect", "-f", "{{len .Containers}}", name,
                                        capture=True, deadline=deadline)
            if inspected is not None and inspected.returncode == 0 and inspected.stdout.strip() == "0":
                return name
            # A leftover attachment or a vanished network: retire it, never share it.
            pool.discard(name)
            try:
                self._remove_resource("network", name, deadline=deadline)
            except DockerCleanupError:
                pass  # Recorded in the registry; the Suite close reports it.
        name = pool.new_name(internal)
        token = name.split("-")[2]
        self._plan_resource("network", name, "network", token)
        try:
            self._create_resource(
                "network", name,
                ["network", "create", *(["--internal"] if internal else []),
                 *self._labels("network", token), "--label", "defuzex.pool=1", name],
                deadline=deadline,
            )
        except BaseException as original:
            # Release a partially created network exactly as per-Case cleanup would.
            try:
                self._remove_resource("network", name)
            except DockerCleanupError as exc:
                raise exc from original
            raise
        pool.adopt(name, lambda value: self._remove_resource("network", value))
        return name

    @timed('Check Docker availability', kind='preparation')
    def _check_available(self, *, deadline: Deadline | None = None) -> None:
        try:
            result = self._run_quiet("info", "--format", "{{.ServerVersion}}", capture=True, deadline=deadline)
        except DockerCommandTimeout as exc:
            raise DockerUnavailableError("Docker daemon availability check timed out") from exc
        if result is None or result.returncode != 0:
            detail = result.stderr.strip() if result is not None else "docker not found"
            raise DockerUnavailableError(f"Docker daemon is unavailable: {detail}")

    def _run(self, *args: str, deadline: Deadline | None = None) -> subprocess.CompletedProcess[str]:
        result = self._run_quiet(*args, capture=True, deadline=deadline)
        if result is None:
            raise DockerRuntimeError("Docker executable was not found")
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            if args[:2] == ('network', 'create') and 'all predefined address pools have been fully subnetted' in detail.lower():
                raise DockerNetworkCapacityError('Docker address pool exhausted; wait for owned networks to be released')
            raise DockerRuntimeError(f"Docker command failed: {detail}")
        return result

    def _run_quiet(
        self, *args: str, capture: bool = False, deadline: Deadline | None = None,
    ) -> subprocess.CompletedProcess[str] | None:
        try:
            return self._commands.run(
                args, control=self.control, timeout=self._limits.command_seconds,
                deadline=deadline,
            )
        except FileNotFoundError:
            return None

    def _build_logs(self) -> Path | None:
        return self.artifact_root / "docker-build" if self.artifact_root is not None else None

    def _resource_identity(self, role: str, suffix: str) -> dict[str, object]:
        return {
            "suite_id": self.identity.get("suite_id") or self.run_id or suffix,
            "job_id": self.identity.get("job_id") or self.run_id or suffix,
            "artifact_run_id": self.identity.get("artifact_run_id") or self.run_id or suffix,
            "role": role,
        }

    def _labels(self, role: str, suffix: str) -> list[str]:
        labels = [part for key, value in self._resource_identity(role, suffix).items()
                  for part in ("--label", f"abb.{key}={value}")]
        # Lets a later process tell an abandoned resource from one in use.
        return [*labels, "--label", f"{ownership.OWNER_LABEL}={ownership.current_owner()}"]

    def _plan_resource(self, kind: str, name: str, role: str, suffix: str) -> None:
        self._resources.plan(kind, name, self._resource_identity(role, suffix))

    def _create_resource(self, kind: str, name: str, arguments: list[str], *, deadline: Deadline | None) -> None:
        try:
            created = self._run(*arguments, deadline=deadline)
        except BaseException as exc:
            if getattr(exc, "docker_client_interrupted", False):
                self._uncertain_resources.add((kind, name))
            raise
        self._resources.created(kind, name, created.stdout.strip())

    def _remove_resource(self, kind: str, name: str, *, deadline: Deadline | None = None) -> None:
        deadline = deadline or Deadline.after(self._limits.cleanup_seconds)
        try:
            arguments = [kind, "rm", *(["--force"] if kind == "container" else []), name]
            if kind == "container" and name.endswith("-offline-runner"):
                arguments.insert(-1, "--volumes")
            removed = self._commands.run(arguments, cleanup=True, timeout=15, deadline=deadline)
            # A container started with auto-removal can still be disappearing
            # after its process exits. Confirm absence within this resource's
            # existing deadline rather than marking the finished run failed.
            while (kind == "container" and removed.returncode and deadline.remaining()
                   and f"removal of container {name} is already in progress" in (removed.stderr or "").lower()):
                time.sleep(min(0.25, deadline.remaining()))
                removed = self._commands.run(arguments, cleanup=True, timeout=15, deadline=deadline)
            if removed.returncode != 0:
                # An interrupted creation may have left nothing. Only explicit
                # absence is success; daemon/network errors must remain visible.
                detail = (removed.stderr or removed.stdout).strip()
                missing = "no such container" if kind == "container" else "no such network"
                if missing not in detail.lower() and not (kind == "network" and "not found" in detail.lower() and name in detail):
                    raise DockerCleanupError(f"Could not remove owned {kind} {name}: {detail}")
                if (kind, name) in self._uncertain_resources:
                    raise DockerCleanupError(
                        f"Creation of {kind} {name} was interrupted and the daemon reports absence; "
                        "a delayed create cannot be ruled out"
                    )
            self._uncertain_resources.discard((kind, name))
            self._resources.removed(kind, name)
        except Exception as exc:
            self._resources.failed(kind, name, str(exc))
            if isinstance(exc, DockerCleanupError):
                raise
            raise DockerCleanupError(f"Could not confirm removal of {kind} {name}: {exc}") from exc


def _model_cache_mount(agent_id: str, *, optional: bool = False) -> str | None:
    """CPU workers can defer loading weights until the first model-backed tool call."""
    import re
    from agentbench.project import project_root
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", agent_id):
        raise DockerRuntimeError("Invalid Agent ID for model cache")
    root = project_root() / "cache" / "model-weights"
    path = root / agent_id
    if optional and not path.exists() and not path.is_symlink():
        return None
    if not path.is_dir() or path.resolve().parent != root.resolve() or path.is_symlink() or "," in str(path):
        raise DockerRuntimeError(f"Prepare cache/model-weights/{agent_id} as a local directory before starting")
    return _bind_mount(path, "/model-weights")


def _bind_mount(source: Path, target: str) -> str:
    return f"type=bind,source={source.resolve()},target={target},readonly"


def _share_input_mount(directory: Path) -> None:
    """Let the container user read the input directory it is given.

    Input files are written by host helpers that create owner-only files (atomic
    JSON writes are 0600). The image's own non-root user can have a different uid,
    so owner-only settings can stop the worker before it can do anything.
    Keep the image identity and share only the explicit read-only input mount.
    Access control for these files is the private run directory that contains the
    mount source, not the mode of a file deliberately handed to the container.
    """
    root = Path(directory)
    if root.is_symlink() or not root.is_dir():
        raise DockerRuntimeError(f"Invocation input must be a real directory: {root}")
    for path in (root, *root.rglob("*")):
        if path.is_symlink():
            raise DockerRuntimeError(f"Invocation input must not contain symlinks: {path}")
        mode = path.stat().st_mode
        path.chmod(mode | (0o055 if path.is_dir() else 0o044))


def _writable_bind_mount(source: Path, target: str) -> str:
    return f"type=bind,source={source.resolve()},target={target}"
