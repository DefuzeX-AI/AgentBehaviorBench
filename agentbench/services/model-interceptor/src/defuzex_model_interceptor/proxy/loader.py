"""mitmproxy script loader using the mounted service configuration."""

from __future__ import annotations

import os
from pathlib import Path

from defuzex_model_interceptor.proxy.addon import ModelInterceptorAddon
from defuzex_model_interceptor.config import ServiceConfig
from defuzex_model_interceptor.config import CONFIG_ENV, DEFAULT_CONFIG


addons = [
    ModelInterceptorAddon(
        ServiceConfig.load(os.environ.get(CONFIG_ENV, DEFAULT_CONFIG))
    )
]

if os.environ.get("ABB_CLIENT_CAPTURE") == "1" and (directory := os.environ.get("ABB_CAPTURE_GATE_DIR")):
    from defuzex_model_interceptor.proxy.capture_gate import CaptureGate

    if os.environ.get("ABB_LOCAL_REPLAY") == "1":
        from defuzex_model_interceptor.proxy.replay_gate import ReplayGate
        addons = [ReplayGate(addons[0], Path(directory), timeout=300)]
    else:
        addons = [CaptureGate(addons[0], Path(directory))]
elif os.environ.get("ABB_LOCAL_REPLAY") == "1":
    raise RuntimeError("Replay requires a capture directory")
