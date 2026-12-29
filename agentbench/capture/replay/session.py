"""Run a captured chat through the normal interactive Agent session."""
from pathlib import Path


def run_replay(agent, provider, *, output, environ, timeout=None, write=print):
    """Start the real worker, advance at turn boundaries, and preserve failures."""
    from agentbench.observe.chat import ChatSession, uninterrupted
    from agentbench.trajectory.metadata import capture_target

    case = provider.case
    if agent.agent_id != case.agent:
        raise ValueError("Replay Agent does not match the package")
    if case.revision and capture_target(agent.path)["architecture"].get("source_revision") != case.revision:
        raise ValueError("Agent source revision differs from the recording")
    if Path(output).resolve().is_relative_to(case.root):
        raise ValueError("Choose a replay output directory outside the original case")
    import tempfile
    session = ChatSession(agent, output=output, environ=case.environment(environ), timeout=timeout,
                          capture=True, replay=provider)
    status, error = "succeeded", None
    restored = tempfile.TemporaryDirectory(prefix="abb-replay-files-") if case.prepared else None
    try:
        if restored:
            case.stage(session, restored.name)
        directory = session.start()
        case.check_placed(session.run.get("prepared"))
        write(f"Replay {case.run_id} -> {directory}")
        if case.prepared:
            write(f"Restored {sum(item['files'] for item in case.prepared)} staged files from the recording")
        if case.stopped:
            write(f"The recording has a failed model request in turn {case.stopped['turn']}. "
                  f"Replaying the {len(case.turns)} turns before it.")
        for i, text in enumerate(case.turns, 1):
            write(f"Replaying turn {i}/{len(case.turns)}")
            result = session.send(text)
            provider.end_turn()
            if result.get("status") != "succeeded":
                status, error = "failed", "Agent turn failed"
                break
            write(str(result.get("output", "")))
    except KeyboardInterrupt:
        status, error = "interrupted", "Replay interrupted"
    except Exception as exc:
        status, error = "failed", provider.failure or f"{type(exc).__name__}: {exc}"
    finally:
        run = uninterrupted(lambda: session.close(status, error))
        if restored:
            restored.cleanup()
    if run is None:
        raise RuntimeError(error or "Replay did not start")
    result = run["replay"]
    write(f"Replay {result['status']}: {result['matched']}/{result['historical_calls']} selected, "
          f"{result['delivered']} delivered.")
    if result["unverified_routing"]:
        write(f"{len(result['unverified_routing'])} replies were chosen by recorded order alone. "
              "Do not count this run with verified replays.")
    if result["error"] or run.get("error"):
        write(result["error"] or run["error"])
    return run
