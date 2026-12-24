"""Activate Vibe's native trace exporter for the run-local collector before ACP starts."""
import os

from vibe.acp.entrypoint import main
from vibe.core.config import VibeConfigSchema
from vibe.core.config.harness_files import init_harness_files_manager
from vibe.core.paths import bootstrap_vibe_home
from vibe.core.tracing import setup_tracing

if __name__ == "__main__":
    bootstrap_vibe_home()
    init_harness_files_manager("user", "project")
    # Only the trace exporter sees these flags. ACP loads its own config.toml,
    # which keeps Sentry and product analytics disabled.
    setup_tracing(VibeConfigSchema(enable_telemetry=True, enable_otel=True,
                                   otel_endpoint=os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"]))
    main()
