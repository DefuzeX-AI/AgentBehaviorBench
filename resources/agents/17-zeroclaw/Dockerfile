# Build the same pinned source and ACP feature set for Linux and Windows.
FROM rust:1.96-bookworm@sha256:a339861ae23e9abb272cea45dfafde21760d2ce6577a70f8a926153677902663 AS zeroclaw_source
COPY install/distribution.json /tmp/source.json
RUN field() { python3 -c "import json,sys;print(json.load(open('/tmp/source.json'))[sys.argv[1]])" "$1"; } \
    && curl -fsSL --retry 3 -o /tmp/source.zip "$(field url)" \
    && echo "$(field sha256)  /tmp/source.zip" | sha256sum -c - \
    && unzip -q /tmp/source.zip -d /tmp \
    && mv "/tmp/zeroclaw-$(field commit)" /src
WORKDIR /src
ENV CARGO_PROFILE_RELEASE_LTO=off CARGO_PROFILE_RELEASE_CODEGEN_UNITS=8 CARGO_BUILD_JOBS=4 CARGO_NET_RETRY=5
ENV ZEROCLAW_FEATURES=channel-matrix,channel-lark,channel-git,whatsapp-web,observability-otel

FROM zeroclaw_source AS zeroclaw_build
RUN --mount=type=cache,id=abb-zc-085-otel-registry,target=/usr/local/cargo/registry \
    --mount=type=cache,id=abb-zc-085-otel-target,target=/src/target,sharing=locked \
    cargo build --locked --release --bin zeroclaw --features "$ZEROCLAW_FEATURES" \
    && install -Dm755 target/release/zeroclaw /out/zeroclaw

# Export a native x64 Windows executable independently of the Linux ABB worker.
FROM zeroclaw_source AS windows_build
RUN rustup target add x86_64-pc-windows-gnu \
    && apt-get update && apt-get install -y --no-install-recommends g++-mingw-w64-x86-64-posix cmake nasm \
    && rm -rf /var/lib/apt/lists/*
ENV CARGO_TARGET_X86_64_PC_WINDOWS_GNU_LINKER=x86_64-w64-mingw32-gcc \
    CC_x86_64_pc_windows_gnu=x86_64-w64-mingw32-gcc CXX_x86_64_pc_windows_gnu=x86_64-w64-mingw32-g++ \
    AR_x86_64_pc_windows_gnu=x86_64-w64-mingw32-ar
RUN --mount=type=cache,id=abb-zc-085-otel-registry,target=/usr/local/cargo/registry \
    --mount=type=cache,id=abb-zc-085-otel-win64,target=/src/target,sharing=locked \
    cargo build --locked --release --jobs 1 --bin zeroclaw --features "$ZEROCLAW_FEATURES" --target x86_64-pc-windows-gnu \
    && mkdir /out && cp target/x86_64-pc-windows-gnu/release/zeroclaw.exe /out/ \
    && cd /out && sha256sum zeroclaw.exe > SHA256SUMS

# Keep the portable distribution self-contained and inspect the PE import table.
RUN cd /out && cp /src/LICENSE-APACHE /src/LICENSE-MIT . \
    && x86_64-w64-mingw32-objdump -p zeroclaw.exe > /tmp/zeroclaw-pe \
    && grep -q 'file format pei-x86-64' /tmp/zeroclaw-pe \
    && grep 'DLL Name:' /tmp/zeroclaw-pe \
    && ! grep -Eiq 'DLL Name: lib(winpthread|gcc|stdc\+\+)' /tmp/zeroclaw-pe \
    && sha256sum -c SHA256SUMS \
    && python3 -m zipfile -c zeroclaw-windows-x64.zip zeroclaw.exe LICENSE-APACHE LICENSE-MIT SHA256SUMS

FROM scratch AS windows
COPY --from=windows_build /out/ /

FROM python:3.12-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends ripgrep ca-certificates curl \
    && rm -rf /var/lib/apt/lists/* && python -m venv /opt/venv
ENV PATH=/opt/zeroclaw/bin:/opt/venv/bin:$PATH PYTHONPATH=/opt/abb-runtime \
    PYTHONUNBUFFERED=1 HOME=/home/agent
WORKDIR /opt/agent
COPY --from=zeroclaw_build /out/zeroclaw /opt/zeroclaw/bin/zeroclaw
RUN /opt/zeroclaw/bin/zeroclaw --version \
    && python -m pip install --no-cache-dir 'opentelemetry-sdk>=1.30,<2' 'jsonschema>=4.23,<5' 'python-dotenv>=1,<2' \
    && useradd --create-home --uid 10001 agent \
    && mkdir -p /home/agent/workspace \
    && chown -R agent:agent /home/agent
COPY .abb-runtime/ /opt/abb-runtime/
COPY agent.toml ./
COPY network/ ./network/
COPY bootstrap/ ./bootstrap/
USER agent

# Headless Chromium for the browser tool. abb-chromium imports the interceptor CA into
# Chromium's NSS store before launch; zz-abb-lean keeps Chromium within the container's
# pid budget (#158).
USER root
RUN apt-get update && apt-get install -y --no-install-recommends chromium libnss3-tools fonts-liberation && rm -rf /var/lib/apt/lists/*
COPY abb-chromium /usr/local/bin/abb-chromium
RUN sed -i 's/\r$//' /usr/local/bin/abb-chromium && chmod 755 /usr/local/bin/abb-chromium
COPY zz-abb-lean /etc/chromium.d/zz-abb-lean

# agent-browser CLI (ZeroClaw's agent_browser backend), native linux binary for the build architecture
USER root
RUN case "$(dpkg --print-architecture)" in arm64) arch=arm64 ;; *) arch=x64 ;; esac \
    && curl -fsSL --retry 3 -o /tmp/agent-browser.tgz https://registry.npmjs.org/agent-browser/-/agent-browser-0.38.1.tgz \
    && echo '89a7df4761ff335e4dd5367e4cf04cecb9ba4e2cc130a0220f798d188414dc6c  /tmp/agent-browser.tgz' | sha256sum -c - \
    && tar -xzf /tmp/agent-browser.tgz -C /tmp package/bin/agent-browser-linux-$arch \
    && install -m 0755 /tmp/package/bin/agent-browser-linux-$arch /usr/local/bin/agent-browser \
    && rm -rf /tmp/agent-browser.tgz /tmp/package && agent-browser --version
USER agent
