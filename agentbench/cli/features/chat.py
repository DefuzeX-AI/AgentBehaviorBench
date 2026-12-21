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
    parser.add_argument("--registry", type=Path, help="Use only this registry, without platform discovery.")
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


def use_utf8_for_redirected_io(streams=None):
    """Read and write UTF-8 when stdin/stdout/stderr are redirected to a file or pipe.

    On Windows a redirected stream uses the locale code page (GBK on Chinese
    systems): one Agent reply character outside it ended the whole chat, and
    UTF-8 input files were misread. A console keeps its own Unicode handling.
    Characters UTF-8 cannot encode (lone surrogates) are written as escapes.
    """
    import sys
    for stream in streams or (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and not stream.isatty():
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")


def execute(args):
    from contextlib import ExitStack
    with ExitStack() as stack:
        return _execute(args, stack)


def _execute(args, stack):
    from agentbench.observe.catalog import enabled_agents, select_agent
    from agentbench.experiment_setup.chat import chat_agent
    use_utf8_for_redirected_io()
    registry = args.registry or DEFAULT_REGISTRY_PATH
    try:
        if args.list:
            records = enabled_agents(registry)
            print(agent_table(records) if records else "No enabled Agents are available")
            return 0
        if not args.agent:
            raise ValueError("Specify an enabled Agent ID; use `agentbench chat --list` to see them")
        if args.timeout is not None and (not math.isfinite(args.timeout) or args.timeout <= 0):
            raise ValueError("--timeout must be finite and positive")
        if args.view:
            from agentbench.cli.viewer.server import require_viewer_assets
            require_viewer_assets()
        record = select_agent(enabled_agents(registry), args.agent)
        load_project_environment(args.env_file)
        agent = stack.enter_context(chat_agent(record, registry, discover=args.registry is None))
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


def chat_in_page(agent, args, environ, *, open_page=None, started=None, guide=None, autostart=False):
    """Open the page, where the user adds files and starts the Agent; Ctrl+C here also ends the chat.

    With ``autostart`` the Agent is started first and the page opens once it
    runs, for an environment that needs no preparation (an issue replay).
    ``started(controller)``, when given, runs once the page is open. An issue
    replay uses it to send its own turns and end the chat; ``guide`` replaces
    the line that tells the user how the chat is driven.
    """
    import webbrowser
    from agentbench.cli.viewer.chat import start_chat_viewer
    from agentbench.observe.chat import report, startup_message
    from agentbench.observe.chat_view import ChatController
    controller = ChatController(agent, output=args.output, environ=environ, timeout=args.timeout)
    building = startup_message(agent)
    guide = guide or "Chat in the page; End chat there or press Ctrl+C here."
    server = None
    try:
        try:
            if autostart:
                print(building, flush=True)
                controller.start()
            else:
                # Reads the Agent's declared workspace, so a broken declaration fails here, not in the page.
                controller.state()
        except Exception as exc:
            print(f"Chat failed: {type(exc).__name__}: {exc}")
            _end(controller)
            return 1
        server, url = start_chat_viewer(controller, host=args.host, port=args.port)
        if autostart:
            print(f"Run: {controller.directory.name}\nView: {url}\n{guide}", flush=True)
        else:
            print(f"{agent.agent_id} is ready; it has not been started.\nView: {url}\n"
                  "Add files in the page if the Agent needs them, then press Start Agent there. "
                  "Press Ctrl+C here to leave.", flush=True)
        if not getattr(args, "no_open", False):
            (open_page or webbrowser.open)(url)
        if started is not None:
            started(controller)
        seen = "ready" if autostart else "preparing"
        while not controller.ended.wait(0.5):
            phase = controller.phase
            if phase == seen or autostart:
                continue
            # The page drives the start; say here what it did.
            if phase == "starting":
                print(building, flush=True)
            elif phase == "ready" and seen in ("preparing", "starting"):
                print(f"Run: {controller.directory.name}\n{guide}", flush=True)
            elif phase == "stopped" and seen in ("preparing", "starting"):
                print(f"Chat failed: {controller.error}\nEnd the chat in the page or press Ctrl+C here.", flush=True)
            seen = phase
        if (controller.run or {}).get("status") == "not_started":
            print("Left before starting; nothing was run.", flush=True)
            # Let the open page read the final state before its server goes away.
            time.sleep(2)
            return 0
        if controller.directory:
            report(controller.run, controller.directory)
        print("The page stays open for reviewing and marking the trajectory; press Ctrl+C to stop it.", flush=True)
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        if not controller.ended.is_set():
            if controller.phase == "starting":
                print("\nThe Agent is still starting; it is removed as soon as the start finishes.", flush=True)
            else:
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
    return 0 if run.get("status") in ("succeeded", "not_started") else 1


FEATURE = CommandFeature(name="chat", help="Chat with one enabled Agent and save its records",
                         description=__doc__, configure=configure_parser, execute=execute)
