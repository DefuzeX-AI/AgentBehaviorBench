"""Chat with one enabled Agent in a single session, then print its record paths."""
import math
import os
import time
from pathlib import Path

from .base import CommandFeature
from .run import DEFAULT_REGISTRY_PATH
from ..environment import load_project_environment
from agentbench.cli.options import configure_env_file, configure_model


def configure_parser(parser):
    from agentbench.cli.viewer.server import DEFAULT_HOST, DEFAULT_PORT
    from .view import viewer_port
    parser.add_argument("agent", metavar="AGENT", nargs="?", help="Enabled Agent ID; see `chat --list`")
    parser.add_argument("--list", action="store_true", help="Show the enabled Agent IDs and their sources, then exit")
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY_PATH)
    parser.add_argument("--output", type=Path, default=Path("results/chat"),
                        help="Chat artifact root; each chat creates a run-ID subdirectory.")
    configure_env_file(parser)
    configure_model(parser, help="Target model name; defaults to the selected provider model")
    parser.add_argument("--timeout", type=float, help="Positive per-turn timeout in seconds")
    parser.add_argument("--view", action="store_true",
                        help="Chat in a local web page with the live trajectory instead of the terminal.")
    parser.add_argument("--host", default=DEFAULT_HOST, help="With --view: viewer host.")
    parser.add_argument("--port", type=viewer_port, default=DEFAULT_PORT,
                        help="With --view: viewer port; a busy port falls back to a free one.")
    parser.add_argument("--no-open", action="store_true", help="With --view: print the page URL without opening a browser.")


def agent_table(records):
    """Render enabled Agents as an aligned Agent ID / source table."""
    rows = [("Agent ID", "Source")] + [(item["agent_id"], item.get("source") or "-") for item in records]
    width = max(len(agent_id) for agent_id, _ in rows)
    lines = [f"{agent_id:<{width}}  {source}" for agent_id, source in rows]
    lines.insert(1, f"{'-' * width}  {'-' * len('Source')}")
    return "\n".join(lines)


def execute(args):
    from agentbench.observe.catalog import enabled_agents, resolve_agent, select_agent
    try:
        if args.list:
            records = enabled_agents(args.registry)
            print(agent_table(records) if records else "No enabled Agents are available")
            return 0
        if not args.agent:
            raise ValueError("Specify an enabled Agent ID; use `agentbench chat --list` to see them")
        if args.timeout is not None and (not math.isfinite(args.timeout) or args.timeout <= 0):
            raise ValueError("--timeout must be finite and positive")
        if args.view:
            from agentbench.cli.viewer.server import require_viewer_assets
            require_viewer_assets()
        agent = resolve_agent(select_agent(enabled_agents(args.registry), args.agent), args.registry)
        load_project_environment(args.env_file)
        environ = dict(os.environ)
        if args.model:
            environ["ABB_MODEL"] = args.model
    except Exception as exc:
        print(f"Chat failed: {exc}")
        return 1
    if args.view:
        return chat_in_page(agent, args, environ)
    from agentbench.cli.terminal_ui.choice_prompt import ask_choice
    from agentbench.cli.terminal_ui.loading import loading_line
    from agentbench.observe.chat import run_chat
    run = run_chat(agent, output=args.output, environ=environ, timeout=args.timeout,
                   choose=ask_choice, waiting=loading_line)
    # Leaving with /exit before /start is the user's choice; input that ended before /start is an error.
    left = run is not None and run["status"] == "not_started" and not run.get("error")
    return 0 if left or (run is not None and run["status"] == "succeeded") else 1


def _end(controller):
    """End the chat and wait for the containers to be removed, despite Ctrl+C."""
    while True:
        try:
            controller.end(wait=True)
            return
        except KeyboardInterrupt:
            print("Still removing the chat containers; please wait.", flush=True)


def chat_in_page(agent, args, environ, *, open_page=None, started=None, guide=None):
    """Start the Agent, then open the page; Ctrl+C here also ends the chat.

    ``started(controller)``, when given, runs once the page is open. An issue
    replay uses it to send its own turns and end the chat; ``guide`` replaces
    the line that tells the user how the chat is driven.
    """
    import webbrowser
    from agentbench.cli.viewer.chat import start_chat_viewer
    from agentbench.observe.chat import report
    from agentbench.observe.chat_view import ChatController
    controller = ChatController(agent, output=args.output, environ=environ, timeout=args.timeout)
    print(f"Starting {agent.agent_id}; the first image build can take several minutes.", flush=True)
    server = None
    try:
        try:
            directory = controller.start()
        except Exception as exc:
            print(f"Chat failed: {type(exc).__name__}: {exc}")
            _end(controller)
            return 1
        server, url = start_chat_viewer(controller, host=args.host, port=args.port)
        guide = guide or "Chat in the page; End chat there or press Ctrl+C here."
        print(f"Run: {directory.name}\nView: {url}\n{guide}", flush=True)
        if not getattr(args, "no_open", False):
            (open_page or webbrowser.open)(url)
        if started is not None:
            started(controller)
        while not controller.ended.wait(0.5):
            pass
        report(controller.run, controller.directory)
        print("The page stays open for reviewing and marking the trajectory; press Ctrl+C to stop it.", flush=True)
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        if not controller.ended.is_set():
            print("\nEnding the chat and saving records...", flush=True)
            _end(controller)
            if controller.run and controller.directory:
                report(controller.run, controller.directory)
        print("Viewer stopped.")
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
    run = controller.run or {}
    return 0 if run.get("status") == "succeeded" else 1


FEATURE = CommandFeature(name="chat", help="Chat with one enabled Agent and save its records",
                         description=__doc__, configure=configure_parser, execute=execute)
