# Build the headless eval-cli for the target Linux architecture in the same build.
FROM rust:1.98.1@sha256:462a9af3c54fb4718850d3c602fc0e54452c20b1c12a4e4080fdb001d4b9acbf AS builder
ARG TARGETARCH
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends cmake lld libclang-dev libasound2-dev libxkbcommon-dev \
    && rm -rf /var/lib/apt/lists/*
# Use the pinned compiler without installing unrelated editor and cross-platform targets.
ENV RUSTUP_TOOLCHAIN=1.98.1 CARGO_NET_GIT_FETCH_WITH_CLI=true CARGO_BUILD_JOBS=4 \
    CARGO_PROFILE_RELEASE_DEBUG=0 CARGO_PROFILE_RELEASE_LTO=false CARGO_PROFILE_RELEASE_CODEGEN_UNITS=16 \
    CARGO_PROFILE_RELEASE_OPT_LEVEL=0
COPY agent/ ./
COPY bootstrap/fix-settings-json.pl /tmp/fix-settings-json.pl
RUN perl /tmp/fix-settings-json.pl
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,target=/usr/local/cargo/git \
    --mount=type=cache,id=zed-eval-${TARGETARCH},target=/app/target \
    cargo build --locked --release --package eval_cli --bin eval-cli \
    && strip -o /eval-cli target/release/eval-cli

FROM python:3.11-slim-trixie
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates git ripgrep curl libasound2t64 libxkbcommon0 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 agent \
    && mkdir -p /home/agent/workspace && chown -R agent:agent /home/agent
ENV PYTHONPATH=/opt/abb-runtime PYTHONUNBUFFERED=1 HOME=/home/agent
RUN python -m pip install --no-cache-dir 'opentelemetry-sdk>=1.30,<2' 'jsonschema>=4.23,<5' 'python-dotenv>=1,<2'
WORKDIR /opt/agent
COPY --from=builder /eval-cli /usr/local/bin/zed-eval-cli
RUN zed-eval-cli --help >/dev/null
COPY agent.toml ./agent.toml
COPY bootstrap/ ./bootstrap/
COPY .abb-runtime/ /opt/abb-runtime/
USER agent
