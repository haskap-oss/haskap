# The Linux execution backend runs at the engine's own architecture: x86-64,
# or ARM64 in the Mac's native Lima VM. Never an emulated container.
FROM ubuntu:26.04

ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       bubblewrap ca-certificates coreutils curl gcc g++ git gpgv iproute2 \
       libcurl4-gnutls-dev make procps python3 python3-dev python3-venv \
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
RUN chown haskap:haskap /opt/haskap \
    && chmod +x /opt/haskap/setup.sh \
    && mkdir -p /home/haskap/haskap-data \
    && chown -R haskap:haskap /home/haskap/haskap-data

ENV HASKAP_HOME=/home/haskap/haskap-data \
    HASKAP_DESKTOP_CONTAINER=1 \
    HASKAP_DESKTOP_PORT=8765 \
    OPENHANDS_SUPPRESS_BANNER=1 \
    PYTHONUNBUFFERED=1
USER haskap
# Health is informational only (nothing waits on it), so check once a minute:
# each check starts a Python interpreter inside the VM.
# Publish only on host loopback. The launcher maps the same port number on
# both sides so the UI's existing same-origin checks require no rewrite.
HEALTHCHECK --interval=60s --timeout=3s --start-period=30s --retries=3 \
    CMD ["python3", "/opt/haskap/desktop/entrypoint.py", "health"]
ENTRYPOINT ["python3", "/opt/haskap/desktop/entrypoint.py"]
CMD ["run"]
