"""Expose the native research workflow with its resumable terminal prompts."""
from pathlib import Path

from agentbench.adapter.langgraph.terminal import NativeTerminal as _NativeTerminal


class NativeTerminal(_NativeTerminal):
    workflow_file = Path(__file__).with_name("native_workflow.py")


def create_graph():
    return NativeTerminal()
