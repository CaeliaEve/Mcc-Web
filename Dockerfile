# syntax=docker/dockerfile:1.7

FROM python:3.12-slim AS builder

WORKDIR /src

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN python -m venv /opt/venv

COPY requirements.txt ./
RUN /opt/venv/bin/pip install --upgrade pip \
    && /opt/venv/bin/pip install -r requirements.txt

COPY pyproject.toml README.md LICENSE ./
COPY mcc_web ./mcc_web
RUN /opt/venv/bin/pip install --no-deps .


FROM python:3.12-slim AS runtime

LABEL org.opencontainers.image.title="Mcc-Web" \
      org.opencontainers.image.description="Pure-Python lightweight headless client & Web console for Minecraft 1.7.10 Forge / GTNH" \
      org.opencontainers.image.url="https://github.com/CaeliaEve/Mcc-Web" \
      org.opencontainers.image.source="https://github.com/CaeliaEve/Mcc-Web" \
      org.opencontainers.image.licenses="GPL-3.0-or-later" \
      org.opencontainers.image.authors="CaeliaEve"

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN groupadd --gid 1000 --system mcc \
    && useradd --uid 1000 --gid mcc --system --home-dir /data --no-create-home --shell /usr/sbin/nologin mcc \
    && mkdir -p /data \
    && chown -R mcc:mcc /data \
    && chmod 700 /data

COPY --from=builder /opt/venv /opt/venv

WORKDIR /data
VOLUME ["/data"]
USER mcc
EXPOSE 8088
STOPSIGNAL SIGTERM

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import sys, urllib.request; resp = urllib.request.urlopen('http://127.0.0.1:8088/healthz', timeout=3); sys.exit(0 if resp.status == 200 else 1)"]

ENTRYPOINT ["python", "-m", "mcc_web.main"]
CMD ["--host", "0.0.0.0", "--port", "8088", "--data-dir", "/data"]
