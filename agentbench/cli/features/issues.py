"""Reproduce a recorded issue of a registered Agent: fetch its package, then replay its scenario or chat in it."""
import json
import math
import os
from pathlib import Path
from types import SimpleNamespace

from .base import CommandFeature
from .run import DEFAULT_REGISTRY_PATH
from ..environment import load_project_environment
from agentbench.cli.options import configure_env_file, configure_model
from agentbench.project import project_root


def configure_parser(parser):
    from agentbench.cli.viewer.server import DEFAULT_HOST, DEFAULT_PORT
    from .view import viewer_port
    parser.add_argument("issue", metavar="AGENT#NUMBER",
                        help="Registered Agent ID and issue number, for example opencode#58775")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--run", action="store_true",
                        help="Send the issue's scenario inputs in order, then end the chat.")
    action.add_argument("--chat", action="store_true",
                        help="Start the issue's environment and chat with the Agent yourself; nothing is sent for you.")
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY_PATH)
    parser.add_argument("--experiments-dir", type=Path, default=project_root() / "experiments",
                        help="Where issue packages and image archives are downloaded and unpacked.")
    parser.add_argument("--output", type=Path, default=Path("results/issues"),
                        help="Record root; each run goes to <output>/<agent>/<number>/<run ID>.")
    configure_env_file(parser)
    configure_model(parser, help="Target model name; defaults to the selected provider model")
    parser.add_argument("--timeout", type=float, help="Positive per-turn timeout in seconds")
    parser.add_argument("--no-view", action="store_true",
                        help="Use the terminal instead of the web page.")
    parser.add_argument("--host", default=DEFAULT_HOST, help="Viewer host.")
    parser.add_argument("--port", type=viewer_port, default=DEFAULT_PORT,
                        help="Viewer port; a busy port falls back to a free one.")
    parser.add_argument("--no-open", action="store_true", help="Print the page URL without opening a browser.")


def prepare(case, experiments, *, write=print):
    """Fetch the issue's package and image; return (bundle registry path, bundle, image source)."""
    from agentbench.experiment_setup.hugingface.bundle import local_package
    from agentbench.experiment_setup.issues.image import ensure_image
    package = local_package(experiments / case.agent_id / case.number, case.url, case.sha256,
                            experiments / "cache", write=write)
    bundle = json.loads((package / "bundle.json").read_text(encoding="utf-8"))
    source = ensure_image(bundle, case.url, experiments / "images", write=write)
    return package / "resources" / "registry.toml", bundle, source


def headless(agent, args, environ, drive):
    """Replay without a page: start the Agent, send the inputs, print the record paths."""
    from agentbench.observe.chat import report
    from agentbench.observe.chat_view import ChatController
    controller = ChatController(agent, output=args.output, environ=environ, timeout=args.timeout)
    print(f"Starting {agent.agent_id}; the first image build can take several minutes.", flush=True)
    try:
        directory = controller.start()
    except Exception as exc:
        print(f"Chat failed: {type(exc).__name__}: {exc}")
        controller.end(wait=True)
        return 1
    print(f"Run: {directory.name}", flush=True)
    try:
        drive(controller)
    except KeyboardInterrupt:
        print("\nEnding the chat and saving records...", flush=True)
        controller.end(wait=True)
    if controller.run and controller.directory:
        report(controller.run, controller.directory)
    return 0 if (controller.run or {}).get("status") == "succeeded" else 1


def terminal_chat(agent, args, environ, started):
    """Chat in the terminal, as `agentbench chat` does; ``started(session)`` runs once the Agent is up."""
    from agentbench.cli.terminal_ui.choice_prompt import ask_choice
    from agentbench.cli.terminal_ui.loading import loading_line
    from agentbench.observe.chat import ChatSession, run_chat

    class Session(ChatSession):
        def start(self):
            directory = super().start()
            started(self)
            return directory

    # The issue's package fixes the environment, so there is nothing to prepare before the start.
    run = run_chat(agent, output=args.output, environ=environ, timeout=args.timeout,
                   session_factory=Session, choose=ask_choice, waiting=loading_line, prepare_first=False)
    return 0 if run is not None and run["status"] == "succeeded" else 1


def execute(args):
    from agentbench.experiment_setup.issues.case import load_case
    from agentbench.experiment_setup.issues.replay import completed, drive, write_record
    from agentbench.observe.catalog import enabled_agents, resolve_agent, select_agent
    try:
        if args.timeout is not None and (not math.isfinite(args.timeout) or args.timeout <= 0):
            raise ValueError("--timeout must be finite and positive")
        if not args.no_view:
            from agentbench.cli.viewer.server import require_viewer_assets
            require_viewer_assets()
        case = load_case(args.registry, args.issue)
        print(f"Issue {case.agent_id}#{case.number}: {case.data.get('title', '')}", flush=True)
        registry, bundle, image_source = prepare(case, args.experiments_dir.resolve())
        agent = resolve_agent(select_agent(enabled_agents(registry), bundle["agent_id"]), registry)
        load_project_environment(args.env_file)
        environ = dict(os.environ)
        if args.model:
            environ["ABB_MODEL"] = args.model
        if case.model:
            print(f"Recorded model: {case.model}; this run uses "
                  f"{args.model or 'the selected provider model'}.", flush=True)
    except Exception as exc:
        print(f"Issue run failed: {exc}")
        return 1
    chat = SimpleNamespace(output=args.output / case.agent_id / case.number, timeout=args.timeout,
                           host=args.host, port=args.port, no_open=args.no_open)

    def record(directory, mode, progress):
        saved = write_record(
            directory, case, mode=mode, progress=progress, model=args.model,
            package={"url": case.url, "sha256": case.sha256, "agent_id": bundle["agent_id"]},
            image={**bundle["image"], "source": image_source})
        print(f"Issue record: {saved}", flush=True)

    if args.chat:
        # The environment is the issue's; what is said in it is up to the user.
        print("The scenario recorded for this issue, for reference:", flush=True)
        for index, text in enumerate(case.scenario, start=1):
            print(f"  {index}. {text}", flush=True)
        if args.no_view:
            return terminal_chat(agent, chat, environ, lambda session: record(session.directory, "chat", []))
        from .chat import chat_in_page
        return chat_in_page(agent, chat, environ, autostart=True,
                            started=lambda controller: record(controller.directory, "chat", []))

    outcome = {}

    def replay(controller):
        outcome["progress"] = drive(controller, case.scenario)
        if controller.directory:
            record(controller.directory, "run", outcome["progress"])

    if args.no_view:
        status = headless(agent, chat, environ, replay)
    else:
        from .chat import chat_in_page
        status = chat_in_page(agent, chat, environ, started=replay, autostart=True,
                              guide="The inputs are sent automatically; press Ctrl+C here to stop.")
    return 0 if status == 0 and completed(outcome.get("progress") or [{"status": "not_sent"}]) else 1


FEATURE = CommandFeature(name="issues", help="Reproduce a recorded issue of a registered Agent",
                         description=__doc__, configure=configure_parser, execute=execute)
