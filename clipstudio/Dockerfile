# ClipStudio: one small image for API, UI and renderer.
# Multi-arch: python:*-slim and Debian's ffmpeg are published for
# linux/arm64 and linux/amd64; nothing here downloads arch-specific binaries.
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core fontconfig \
 && fc-cache -f \
 && rm -rf /var/lib/apt/lists/*

RUN groupadd --system --gid 10001 clipstudio \
 && useradd --system --uid 10001 --gid clipstudio --home /app --shell /usr/sbin/nologin clipstudio

WORKDIR /app
COPY clipstudio/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY clipstudio/app ./app
COPY clipstudio/web ./web
# Upstream licence and attribution travel with the image (SupoClip licence s.6).
COPY LICENSE ./LICENSE
COPY clipstudio/NOTICE.md ./NOTICE.md

RUN mkdir -p /data/tmp /data/settings /data/models && chown -R clipstudio:clipstudio /data
USER clipstudio

ENV CLIPSTUDIO_DATA_DIR=/data/tmp \
    CLIPSTUDIO_SETTINGS_DIR=/data/settings \
    CLIPSTUDIO_MODELS_DIR=/data/models \
    HF_HOME=/data/models/hf \
    HF_HUB_DISABLE_TELEMETRY=1

EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4).status == 200 else 1)"

# One process: the render queue lives in it, so never run more than one worker.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1", \
     "--proxy-headers", "--no-server-header"]
# Proxy headers are trusted only from FORWARDED_ALLOW_IPS (uvicorn default
# 127.0.0.1). Set it to your reverse proxy's address; never to "*".
