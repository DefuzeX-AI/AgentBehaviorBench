# syntax=docker/dockerfile:1.7

FROM ghcr.io/astral-sh/uv:0.11.28 AS uv

FROM python:3.12.13-slim-bookworm AS runtime

WORKDIR /opt/agent/agent
RUN ln -s /opt/agent/agent /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    DOCMIND_EMBEDDING__CACHE_FOLDER=/app/hf-models \
    DOCMIND_PARSING__MODEL_CACHE_DIR=/app/parser-models \
    HF_HUB_CACHE=/app/hf-models \
    HF_HUB_DISABLE_TELEMETRY=1 \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    LLAMA_INDEX_CACHE_DIR=/app/hf-models \
    VIRTUAL_ENV=/app/.venv \
    PATH="/app/.venv/bin:$PATH"

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        libgl1 \
        libglib2.0-0 \
        libgomp1 \
        libmagic1 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 --shell /usr/sbin/nologin docmind
COPY --chown=docmind:docmind agent/pyproject.toml agent/uv.lock ./

# Install directly into the final venv. The uv executable is mounted only
# for this step, and the temporary compiler and uv cache leave no image layer.
RUN --mount=type=bind,from=uv,source=/uv,target=/usr/local/bin/uv \
    apt-get update && apt-get install -y --no-install-recommends build-essential \
    && UV_HTTP_TIMEOUT=3600 UV_HTTP_RETRIES=20 UV_CONCURRENT_DOWNLOADS=1 \
        UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/app/.venv \
        uv sync --frozen --no-dev --no-install-project --no-cache \
    && /app/.venv/bin/python -m ensurepip --upgrade \
    && /app/.venv/bin/python -m pip install --no-cache-dir 'jsonschema>=4.23,<5' opentelemetry-sdk opentelemetry-exporter-otlp-proto-http \
    && apt-get purge -y --auto-remove build-essential \
    && rm -rf /var/lib/apt/lists/* \
    && chown -R docmind:docmind /app/.venv \
    && mkdir -p /app/data /app/cache /app/logs /app/hf-models /app/parser-models \
    && chown docmind:docmind /app/data /app/cache /app/logs /app/hf-models /app/parser-models

COPY --chown=docmind:docmind agent/tools/models/pull.py ./tools/models/pull.py
COPY --chown=docmind:docmind agent/src/config/embedding_defaults.py ./src/config/embedding_defaults.py
COPY --chown=docmind:docmind agent/src/processing/parsing ./src/processing/parsing

ENV HOME=/home/docmind
USER docmind

# Download the canonical model snapshots directly into their final image path.
# Scope the Hub/Xet temporary cache to this RUN, then reclaim it before commit.
RUN HF_HUB_OFFLINE=0 TRANSFORMERS_OFFLINE=0 HF_HOME=/tmp/docmind-hub \
        HF_XET_CHUNK_CACHE_SIZE_BYTES=0 \
    python tools/models/pull.py --all --cache_dir /app/hf-models \
    && rm -rf /tmp/docmind-hub

# Install only the independently verified Docling layout manifest to the
# parser directory. Keep any downloader-side cache temporary as well.
RUN HF_HUB_OFFLINE=0 TRANSFORMERS_OFFLINE=0 HF_HOME=/tmp/docmind-parser-hub \
        HF_HUB_CACHE=/tmp/docmind-parser-hub/hub HF_XET_CHUNK_CACHE_SIZE_BYTES=0 \
    python tools/models/pull.py --parser-defaults --parser-cache-dir /app/parser-models \
    && rm -rf /tmp/docmind-parser-hub

# Keep the model layers independent of unrelated application source changes.
COPY --chown=docmind:docmind agent/README.md agent/app.py ./
COPY --chown=docmind:docmind agent/.streamlit/config.toml ./.streamlit/config.toml
COPY --chown=docmind:docmind agent/src ./src
COPY --chown=docmind:docmind agent/scripts/container_entrypoint.sh agent/scripts/container_health.py agent/scripts/parser_health.py ./scripts/

# Check the locked package and pinned layout integrity in the final image.
RUN --network=none python scripts/parser_health.py --check

# RapidOCR owns the default ONNX files shipped in its locked wheel. Prove the
# complete offline inference path with the same original OCR fixture.
RUN --network=none python - <<'PY'
from pathlib import Path

import cv2
import numpy as np

from src.processing.parsing.backends.rapidocr_backend import run_rapidocr

path = Path("/tmp/rapidocr-offline.png")
image = np.full((220, 900, 3), 255, dtype=np.uint8)
cv2.putText(
    image,
    "DOCMIND OCR",
    (35, 145),
    cv2.FONT_HERSHEY_SIMPLEX,
    2.6,
    (0, 0, 0),
    6,
    cv2.LINE_AA,
)
if not cv2.imwrite(str(path), image):
    raise SystemExit("failed to write the RapidOCR smoke fixture")
if "DOCMIND OCR" not in run_rapidocr(path):
    raise SystemExit("RapidOCR packaged-model inference failed")
path.unlink()
PY

# Separate the retrieval model checks so each process releases its model
# tensors before the next inference on the ARM64 build host.
RUN --network=none python - <<'PY'
from llama_index.core import Settings
from src.config.integrations import setup_llamaindex

setup_llamaindex(force_llm=True, force_embed=True)
embedding = getattr(Settings, "_embed_model", None)
if embedding is None or type(embedding).__name__ == "MockEmbedding":
    raise SystemExit("canonical BGE-M3 embedding did not load from the image")
if len(embedding.get_text_embedding("docmind readiness")) != 1024:
    raise SystemExit("canonical BGE-M3 embedding dimension is not 1024")
PY

RUN --network=none python - <<'PY'
from pathlib import Path
from fastembed import SparseTextEmbedding
from src.config.embedding_defaults import DEFAULT_BM42_MODEL_ID
from tools.models.pull import resolve_bm42_snapshot

bm42_snapshot = resolve_bm42_snapshot(
    Path("/app/hf-models"),
    local_files_only=True,
)
bm42 = SparseTextEmbedding(
    model_name=DEFAULT_BM42_MODEL_ID,
    cache_dir="/app/hf-models",
    providers=["CPUExecutionProvider"],
    cuda=False,
    local_files_only=True,
    specific_model_path=bm42_snapshot,
)
document_sparse = next(bm42.embed("offline document readiness"))
query_sparse = next(bm42.query_embed("readiness"))
if not len(document_sparse.indices) or not len(query_sparse.indices):
    raise SystemExit("canonical BM42 document/query inference failed")
PY

RUN --network=none python - <<'PY'
from llama_index.core.schema import NodeWithScore, TextNode
from src.retrieval.reranking import build_text_reranker

reranker = build_text_reranker(top_n=1)
if type(reranker).__name__ == "NoOpTextReranker":
    raise SystemExit("canonical BGE reranker did not load from the image")
reranked = reranker.postprocess_nodes(
    [NodeWithScore(node=TextNode(text="offline readiness"), score=1.0)],
    query_str="readiness",
)
if len(reranked) != 1:
    raise SystemExit("canonical BGE reranker inference failed")
PY

RUN --network=none python - <<'PY'
import torch
from src.utils.vision_siglip import load_siglip, siglip_features

siglip, processor, _device = load_siglip(device="cpu")
inputs = processor(
    text=["offline readiness"],
    padding="max_length",
    return_tensors="pt",
)
with torch.no_grad():
    features = siglip_features(siglip.get_text_features(**inputs))
if getattr(features, "shape", (0,))[0] != 1:
    raise SystemExit("canonical SigLIP inference failed")
PY

USER root
WORKDIR /opt/agent
COPY .abb-runtime/ /opt/abb-runtime/
COPY bindings/ ./bindings/
COPY agent.toml ./agent.toml
ENV PYTHONPATH=/opt/abb-runtime:/app
ENTRYPOINT []
USER docmind
