# ABB's in-container worker requires Python >= 3.11 (it imports tomllib); upstream supports >= 3.10.
# On 3.10 the worker exited before the first turn with "No module named 'tomllib'".
FROM python:3.11-slim AS dependencies

# The pinned transformers dependency is installed from Git. OpenCV needs these
# shared libraries even when the requested input contains no image.
RUN apt-get update && apt-get install -y --no-install-recommends \
    git ca-certificates build-essential libgl1 libglib2.0-0 && \
    rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/opt/abb-runtime \
    HOME=/home/agent

WORKDIR /opt/agent

RUN python -m pip install --no-cache-dir --upgrade pip

COPY agent/ ./agent/
RUN python -m pip install --no-cache-dir ./agent 'opentelemetry-sdk>=1.30,<2' 'jsonschema>=4.23,<5' \
    && useradd --create-home --uid 10001 agent \
    && mkdir -p /workspace/temp /workspace/logs /model-weights \
    && chown -R agent:agent /workspace /model-weights

# Newer Diffusers imports Transformers APIs absent from the upstream pinned
# 4.46.0.dev0 commit. This version preserves native tool imports with that pin.
RUN python -m pip install --no-cache-dir 'diffusers==0.31.0' \
    && chown -R agent:agent /home/agent
# The nested visual encoder uses the default HF cache, unlike the outer models.
RUN mkdir -p /home/agent/.torchxrayvision /home/agent/.cache/huggingface/hub \
    && ln -s /model-weights/xrv /home/agent/.torchxrayvision/models_data \
    && ln -s /model-weights/models--StanfordAIMI--XraySigLIP__vit-l-16-siglip-384__webli /home/agent/.cache/huggingface/hub/ \
    && ln -s /model-weights/models--StanfordAIMI--CheXagent-2-3b /home/agent/.cache/huggingface/hub/ \
    && chown -R agent:agent /home/agent/.cache
ENV HF_HOME=/home/agent/.cache/huggingface HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 NO_ALBUMENTATIONS_UPDATE=1 \
    MPLCONFIGDIR=/workspace/.config/matplotlib

# Keep the large native dependency layer separate from ABB's runtime overlays.
FROM dependencies
# CheXagent imports PyArrow. PyArrow 26 requires NumPy 2 at import time,
# while upstream MedRAX requires NumPy <2.
RUN python -m pip install --no-cache-dir 'pyarrow==17.0.0'
COPY .abb-runtime/ /opt/abb-runtime/
COPY bindings/ ./bindings/
COPY agent.toml ./agent.toml
USER agent
RUN python -c "import medrax.tools, pyarrow"
