# Install pinned Mini-Agent source with its uv.lock dependency closure (hash-checked, from
# PyPI) into its own venv; its ACP server is `mini_agent.acp` (`mini-agent-acp`).
FROM python:3.12-bookworm
RUN python -m venv /opt/venv && python -m venv /opt/mini-agent
ENV PATH=/opt/venv/bin:$PATH PYTHONPATH=/opt/abb-runtime \
    PYTHONUNBUFFERED=1 HOME=/home/agent
WORKDIR /opt/agent
COPY agent/ ./agent/
# uv exports the lock (whose wheel URLs point at a PyPI mirror) so pip installs the same
# pinned versions and hashes from PyPI. uv stays installed: Mini-Agent's system prompt
# directs Python work through `uv`. read_file needs tiktoken's cl100k_base encoding, which
# is fetched here (tiktoken verifies its hash) because its download host is not admitted.
RUN python -m pip install --no-cache-dir 'uv==0.11.15' \
    && uv export --project agent --frozen --no-dev --no-emit-project \
       --format requirements-txt -o /tmp/mini-agent-requirements.txt \
    && /opt/mini-agent/bin/python -m pip install --no-cache-dir --require-hashes --no-deps \
       -r /tmp/mini-agent-requirements.txt \
    && /opt/mini-agent/bin/python -m pip install --no-cache-dir --no-deps ./agent \
    && /opt/mini-agent/bin/python -c 'import mini_agent.acp' \
    && TIKTOKEN_CACHE_DIR=/opt/mini-agent-tiktoken /opt/mini-agent/bin/python \
       -c 'import tiktoken; tiktoken.get_encoding("cl100k_base")' \
    && chmod -R a+rX /opt/mini-agent-tiktoken \
    && rm /tmp/mini-agent-requirements.txt \
    && python -m pip install --no-cache-dir 'opentelemetry-sdk>=1.30,<2' 'jsonschema>=4.23,<5' 'python-dotenv>=1,<2' \
    && useradd --create-home --uid 10001 agent \
    && mkdir -p /home/agent/workspace \
    && chown -R agent:agent /home/agent
COPY .abb-runtime/ /opt/abb-runtime/
# ACP runs under /opt/mini-agent rather than the worker's interpreter.
RUN /opt/mini-agent/bin/python -m pip freeze --exclude-editable | sed '/ @ file:/d' > /tmp/mini-agent-pins \
    && /opt/mini-agent/bin/python -m pip install --no-cache-dir -c /tmp/mini-agent-pins \
       opentelemetry-distro==0.66b2 opentelemetry-exporter-otlp-proto-http==1.45.2 \
       openinference-instrumentation-openai==0.1.78
COPY agent.toml ./
COPY network/ ./network/
COPY bootstrap/ ./bootstrap/
USER agent
