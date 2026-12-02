"""Invoke Curie's complete native graph, preserving clarification and tools."""
import asyncio
import importlib
import json
import os
from pathlib import Path
import sys
import uuid

MODEL = "openai/gpt-4o-mini"


def credential_file(environ):
    """Render setup/env.sh as the native launcher writes it from its api_keys."""
    keys = {"MODEL": MODEL, "OPENAI_API_KEY": environ["OPENAI_API_KEY"]}
    return "".join(f'export {key}="{value}"\n' for key, value in keys.items())


# Where the chat page's "Add dataset" entry (web/src/chat/ui/curie) puts files; a
# folder named "dataset" added in the terminal before the first message lands here too.
DATASET = Path("/opt/agent/home/dataset")


def dataset_settings(deployment, text, run, *, dataset=DATASET, workspace=Path("/workspace")):
    """Configuration the native launcher adds when the user supplies a dataset.

    The launcher mounts the dataset at ``workspace/<job_name>_dataset`` and keeps
    the question file in the workspace, where the native data-analysis tool looks
    for both. Without added files the configuration stays dataset-free.
    """
    if not dataset.is_dir() or not any(dataset.iterdir()):
        return {}
    mounted = workspace / f"{deployment['job_name']}_dataset"
    if not mounted.exists():
        mounted.symlink_to(dataset, target_is_directory=True)
    question = workspace / f"{deployment['job_name']}_{run}.txt"
    question.write_text(text)
    return {"dataset_dir": str(dataset), "question": str(question)}


class NativeCurie:
    def invoke(self, value, config=None):
        text = value.get("message", "") if isinstance(value, dict) else str(value)
        os.chdir("/curie")
        if "/curie" not in sys.path:
            sys.path.insert(0, "/curie")
        os.environ.update(MODEL=MODEL, RUNTIME="local")
        run = uuid.uuid4().hex
        logs = Path("/logs")/run
        logs.mkdir(parents=True)
        question = logs/"question.txt"
        question.write_text(text)
        deployment = json.loads(Path("configs/base_config.json").read_text())
        # The native launcher stores the question file as an absolute path (read back
        # as "/all" + path) and the log file relative to the repository root.
        deployment.update(unique_id=run, iteration=1, codebase_dir="", base_dir="/all",
            log_filename=f"logs/{run}/curie.log", exp_plan_filename=f"/logs/{run}/question.txt")
        deployment.update(dataset_settings(deployment, text, run))
        path = logs/"config.json"
        path.write_text(json.dumps(deployment))
        # The native coding tools read setup/env.sh on every call and derive the
        # OpenHands configuration (../workspace/config.toml) from it.
        credentials = Path("setup/env.sh")
        credentials.write_text(credential_file(os.environ))
        credentials.chmod(0o600)
        previous = sys.argv
        try:
            sys.argv = ["construct_workflow_graph.py", str(path)]
            native = importlib.import_module("construct_workflow_graph")
            graph, metadata, native_config = native.build_graph(native.State, str(path))
        finally:
            sys.argv = previous
        metadata.put(("admin", "exp-sched"), "question", text)
        # Keep the caller's live callbacks, tags and metadata; add the limit and
        # thread identity the native entrypoint applies when the caller set none.
        run_config = dict(config or {})
        run_config.setdefault("recursion_limit",
            native_config.get("max_global_steps", 20) + native.settings.CONCLUDER_BUFFER_STEPS)
        configurable = dict(run_config.get("configurable") or {})
        configurable.setdefault("thread_id", "main_graph_id")
        run_config["configurable"] = configurable
        return graph.invoke({"messages": [("user", text)], "is_terminate": False,
            "is_user_input_done": not native_config.get("is_user_interrupt_allowed", False)},
            config=run_config)

    async def ainvoke(self, value, config=None):
        return await asyncio.to_thread(self.invoke, value, config)


def create_graph():
    return NativeCurie()
