#!/bin/sh
set -eu
set -- serve acp /opt/agent/bootstrap/agent.yaml
if [ -z "${OTEL_EXPORTER_OTLP_ENDPOINT:-}" ]; then
    exec docker-agent "$@"
fi

# This release exits on ACP EOF without waiting for the Go trace batcher.
# Forward stdin as it arrives, then allow the five-second batch to export
# before delivering EOF. The adapter bounds shutdown and owns the whole group.
{ cat; sleep 6; } | docker-agent --otel "$@"
