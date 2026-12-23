FROM python:3.12-slim

ARG ABB_PIP_INDEX_URL=https://pypi.org/simple
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/opt/abb-runtime:/opt/agent/agent \
    CHECKPOINT_BACKEND=disabled \
    PIP_INDEX_URL=${ABB_PIP_INDEX_URL} \
    PIP_DEFAULT_TIMEOUT=180 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /opt/agent

# Install the pinned upstream runtime, including SearchAgent and its sandbox SDKs.
RUN useradd --create-home --uid 10001 agent
COPY agent/pyproject.toml agent/uv.lock ./agent/
RUN python -m pip install --no-cache-dir 'uv==0.13.13' \
    && cd agent \
    && uv export --frozen --no-dev --no-emit-project -o /tmp/lambchat.txt \
         > /dev/null \
    && uv pip install --system --no-cache --index-url "$ABB_PIP_INDEX_URL" -r /tmp/lambchat.txt \
    && rm /tmp/lambchat.txt

COPY .abb-runtime/ /opt/abb-runtime/
COPY agent/src ./agent/src/
COPY bindings/ ./bindings/
COPY agent.toml ./agent.toml
COPY source-manifest.json ./source-manifest.json

RUN chown -R agent:agent /opt/agent

USER agent
