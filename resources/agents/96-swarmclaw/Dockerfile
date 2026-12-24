FROM node:22-bookworm-slim AS common
ENV ONNXRUNTIME_NODE_INSTALL_CUDA=skip PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/home/agent PATH=/opt/python/bin:$PATH
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-venv build-essential git curl unzip \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/python \
    && pip install --no-cache-dir 'agent-client-protocol>=0.7,<1' httpx 'jsonschema>=4.23,<5' opentelemetry-sdk opentelemetry-exporter-otlp-proto-http
WORKDIR /opt/agent/agent
FROM common AS dependencies
COPY agent/ ./
RUN CI=1 npm ci && SWARMCLAW_BUILD_MODE=1 npm run build:ci \
    && cp -r public .next/standalone/public \
    && mkdir -p .next/standalone/.next && cp -r .next/static .next/standalone/.next/static \
    && useradd --create-home --uid 10001 agent && mkdir /workspace && chown agent:agent /workspace
FROM common
WORKDIR /opt/agent
COPY agent/ ./agent/
COPY --from=dependencies /opt/agent/agent/.next/standalone/ ./agent/.next/standalone/
COPY .abb-runtime/ /opt/abb-runtime/
COPY bootstrap/ ./bootstrap/
COPY agent.toml ./agent.toml
ENV PYTHONPATH=/opt/abb-runtime
RUN useradd --create-home --uid 10001 agent && mkdir /workspace && chown agent:agent /workspace
USER agent
