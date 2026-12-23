# Install the pinned Agentao release (hash-locked pip closure) into its own venv; its ACP server is built in.
FROM python:3.12-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends ripgrep \
    && rm -rf /var/lib/apt/lists/* && python3 -m venv /opt/venv && python3 -m venv /opt/agent-venv
ENV PATH=/opt/venv/bin:$PATH PYTHONPATH=/opt/abb-runtime \
    PYTHONUNBUFFERED=1 HOME=/home/agent
WORKDIR /opt/agent
COPY agent/ ./agent/
RUN /opt/agent-venv/bin/python -m pip install --no-cache-dir --require-hashes -r agent/requirements.txt \
    && /opt/agent-venv/bin/agentao --version \
    && /opt/venv/bin/python -m pip install --no-cache-dir 'opentelemetry-sdk>=1.30,<2' 'jsonschema>=4.23,<5' 'python-dotenv>=1,<2' \
    && useradd --create-home --uid 10001 agent \
    && mkdir -p /home/agent/workspace \
    && chown -R agent:agent /home/agent
RUN /opt/agent-venv/bin/python -m pip freeze > /tmp/agent-pins \
    && /opt/agent-venv/bin/python -m pip install --no-cache-dir -c /tmp/agent-pins \
       opentelemetry-distro==0.66b1 opentelemetry-exporter-otlp-proto-http==1.45.1 \
       openinference-instrumentation-openai==0.1.78
COPY .abb-runtime/ /opt/abb-runtime/
COPY agent.toml ./
COPY network/ ./network/
COPY bootstrap/ ./bootstrap/
USER agent
