# Practice Desk: one image = API + web UI + background worker (separate process).
# Works on Hugging Face Spaces (Docker SDK, port 7860), Render, Fly.io, or any Docker host.

# ---- 1. build the React SPA
FROM node:20-alpine AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---- 2. runtime (Ubuntu 24.04: Tesseract 5.3.4, Python 3.12)
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    DATA_DIR=/data PORT=7860 SEED_DEMO=1 COOKIE_SECURE=1 OMP_THREAD_LIMIT=1 PATH=/opt/venv/bin:$PATH
# tesseract (primary OCR + orientation), libgl/glib for opencv used by the secondary OCR engine
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-venv tesseract-ocr tesseract-ocr-eng tesseract-ocr-osd libgl1 libglib2.0-0t64 ca-certificates \
    && rm -rf /var/lib/apt/lists/* && python3 -m venv /opt/venv
WORKDIR /app
COPY backend/requirements.txt backend/requirements.txt
RUN pip install -r backend/requirements.txt
COPY backend/app backend/app
COPY scripts/start.sh scripts/start.sh
COPY fixtures fixtures
COPY --from=web /web/dist frontend/dist
# Run as an unprivileged user (uid 1000 is what Hugging Face Spaces expects).
RUN (userdel -r ubuntu 2>/dev/null || true) && useradd -m -u 1000 app && mkdir -p /data && chown -R app:app /data /app
USER app
EXPOSE 7860
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s CMD python -c "import urllib.request,os;urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"7860\")}/api/health',timeout=4)"
CMD ["bash", "scripts/start.sh"]
