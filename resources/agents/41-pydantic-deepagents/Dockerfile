FROM python:3.12-slim-bookworm
RUN sed -i 's|http://deb.debian.org|https://mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list.d/debian.sources && apt-get -o Acquire::Retries=2 update && apt-get -o Acquire::Retries=2 install -y --no-install-recommends git ripgrep ca-certificates && rm -rf /var/lib/apt/lists/* && python -m venv /opt/venv && python -m venv /opt/agent-venv
ENV PATH=/opt/venv/bin:$PATH PYTHONPATH=/opt/abb-runtime PYTHONUNBUFFERED=1 HOME=/home/agent
WORKDIR /opt/agent
COPY agent/ ./agent/
# bootstrap/bridge.py uses the 0.12 ACP helpers (start_tool_call, ...). pydantic-deep[acp] only asks for
# >=0.8.0, so the Agent venv resolved 1.1.0, which no longer exports them, and the server exited at import.
# Exclude upstream example session histories before committing the dependency layer.
RUN --mount=type=cache,target=/root/.cache/pip export PIP_CACHE_DIR=/root/.cache/pip && /opt/agent-venv/bin/python -m pip install -r agent/requirements.txt 'agent-client-protocol==0.12.1' \
    && rm -rf /opt/agent-venv/lib/python3.12/site-packages/apps/deepresearch/workspaces \
    && python -m pip install 'agent-client-protocol==0.12.1' 'opentelemetry-sdk>=1.30,<2' 'jsonschema>=4.23,<5' 'python-dotenv>=1,<2' && useradd --create-home --uid 10001 agent && mkdir -p /home/agent/workspace && chown -R agent:agent /home/agent
# The PydanticAI Agent and its exporter must share the process-local provider.
RUN --mount=type=cache,target=/root/.cache/pip /opt/agent-venv/bin/python -m pip freeze --exclude-editable | sed '/ @ /d' > /tmp/pydantic-pins \
    && /opt/agent-venv/bin/python -m pip install -c /tmp/pydantic-pins \
       opentelemetry-exporter-otlp-proto-http==1.46.1
COPY .abb-runtime/ /opt/abb-runtime/
COPY agent.toml ./
COPY network/ ./network/
COPY bootstrap/ ./bootstrap/
USER agent
