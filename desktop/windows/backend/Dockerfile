# The Linux execution backend runs at the engine's own architecture: x86-64,
# or ARM64 (Docker on an ARM64 Windows/Linux host). Never an emulated
# container: the launcher builds with --platform set to the engine's own
# machine.
#
# Base image pinned to the official ubuntu:26.04 multi-architecture index.
# checked: 2026-11-02 against docker-library/repo-info repos/ubuntu/remote/26.04.md
# (the publisher's record) and the registry's Docker-Content-Digest. Its per-arch
# manifests, the ones the --platform build selects:
#   linux/amd64     sha256:157dc3d6e4a3e4f2c68d12df9df9ed6e808b59af6d4c3757b432b4f519916725
#   linux/arm64/v8  sha256:86eb1bc1059720a19a777ba5a109e9ee3690d5dfe3e319871a6d6beb86fb7f85
FROM ubuntu:26.04@sha256:6a06111c3b0a8600feadb270aec771dc239bf407b25625f93f44ab00e11f4d3c AS native

# Haskap's native parts (harness/platform/): the exec check's supervisor, the per-tool-call helper
# and the library that is part of Haskap's backend, built from the staged source with Ubuntu's own
# Rust (apt, signed like the packages below) at the engine's architecture. Only these three reach the image, in harness/platform/bin,
# where Haskap looks first (harness.runtime.execve_guard, adapters/_shared/injail/helper_bin,
# harness.platform.native).
# The helper embeds the scripts it acts for (the injail helpers, the jail's relays and launcher,
# env_exec, the way-out forwarder), so those are copied too. Cargo.lock pins
# every crate by checksum (--locked).
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates cargo gcc libc6-dev rustc \
    && rm -rf /var/lib/apt/lists/*
COPY harness/platform/linux/command-check /src/harness/platform/linux/command-check
COPY harness/platform/shared/sandbox-helpers /src/harness/platform/shared/sandbox-helpers
COPY harness/platform/shared/native /src/harness/platform/shared/native
COPY adapters/_shared/injail /src/adapters/_shared/injail
COPY adapters/claude_code_adapter/shim/claude_shell.py /src/adapters/claude_code_adapter/shim/
COPY harness/platform/linux/netjail.py harness/platform/linux/netjail_forward.py /src/harness/platform/linux/
COPY harness/runtime/env_exec.py /src/harness/runtime/
COPY harness/subscription/claude_forward.py /src/harness/subscription/
# Built into /build, so a target/ folder in the context is never reused; each in its own
# folder, so harness/platform/shared/sandbox-helpers/.cargo/config.toml applies (a static helper).
# The image is built once for everyone, so all of it is optimised whole.
ENV CARGO_PROFILE_RELEASE_LTO=true CARGO_PROFILE_RELEASE_CODEGEN_UNITS=1
RUN cd /src/harness/platform/linux/command-check && cargo build --release --locked --target-dir /build/exec_guard \
    && cd /src/harness/platform/shared/sandbox-helpers && cargo build --release --locked --target-dir /build/helpers \
    && cd /src/harness/platform/shared/native && cargo build --release --locked --target-dir /build/native \
    && mkdir /out \
    && cp /build/exec_guard/release/haskap-exec-guard /build/helpers/release/haskap-helper \
       /build/native/release/libhaskap_native.so /out/

FROM ubuntu:26.04@sha256:6a06111c3b0a8600feadb270aec771dc239bf407b25625f93f44ab00e11f4d3c

ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       bubblewrap ca-certificates cmake coreutils curl gcc g++ git gpgv iproute2 \
       libcurl4-gnutls-dev make patch procps python3 python3-dev python3-venv \
       sudo tar xz-utils zlib1g-dev \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 --shell /bin/bash haskap \
    && printf '%s\n' \
       'haskap ALL=(root) NOPASSWD: /usr/bin/apt-get' \
       'haskap ALL=(root) NOPASSWD: /usr/bin/env DEBIAN_FRONTEND=noninteractive apt-get *' \
       > /etc/sudoers.d/haskap-setup \
    && chmod 0440 /etc/sudoers.d/haskap-setup \
    && visudo -cf /etc/sudoers.d/haskap-setup

WORKDIR /opt/haskap
COPY --chown=haskap:haskap . /opt/haskap
# WORKDIR made /opt/haskap as root and COPY --chown changes only what it
# copies; setup makes .venv there.
COPY --from=native --chown=haskap:haskap /out/ /opt/haskap/harness/platform/bin/
RUN chown haskap:haskap /opt/haskap \
    && chmod +x /opt/haskap/setup.sh \
    && mkdir -p /home/haskap/haskap-data \
    && chown -R haskap:haskap /home/haskap/haskap-data

ENV HASKAP_HOME=/home/haskap/haskap-data \
    HASKAP_DESKTOP_CONTAINER=1 \
    HASKAP_DESKTOP_PORT=8765 \
    PYTHONUNBUFFERED=1
USER haskap
# Health is informational only (nothing waits on it), so check once a minute:
# each check starts a Python interpreter inside the VM.
# Publish only on host loopback. The launcher maps the same port number on
# both sides so the UI's existing same-origin checks require no rewrite.
# The first start runs setup.sh (toolchains, ~10 minutes) before the server listens. The
# start period matches the launcher's 30-minute START_TIMEOUT, so Docker reports
# "starting" rather than "unhealthy" meanwhile; the start interval makes it healthy
# within seconds of the server answering. Failures after that count as usual.
HEALTHCHECK --interval=60s --timeout=3s --start-period=30m --start-interval=10s --retries=3 \
    CMD ["python3", "/opt/haskap/desktop/entrypoint.py", "health"]
ENTRYPOINT ["python3", "/opt/haskap/desktop/entrypoint.py"]
CMD ["run"]
