# Hugging Face Space Dockerfile: builds Practice Desk from the public GitHub repository, so the Space
# itself only needs this file and README.md (no binary files in the Space repo).
# Set REPO_URL (and optionally REF) below, or as Space "Variables" (they are passed as build args).
ARG REPO_URL=https://github.com/Al0kMishra/practice-desk.git
ARG REF=main

FROM node:20-alpine AS src
ARG REPO_URL
ARG REF
RUN apk add --no-cache git && git clone --depth 1 --branch "$REF" "$REPO_URL" /src

FROM node:20-alpine AS web
WORKDIR /web
COPY --from=src /src/frontend/ ./
RUN npm ci --no-audit --no-fund && npm run build

FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    DATA_DIR=/data PORT=7860 SEED_DEMO=1 COOKIE_SECURE=1 OMP_THREAD_LIMIT=1 PATH=/opt/venv/bin:$PATH
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-venv tesseract-ocr tesseract-ocr-eng tesseract-ocr-osd libgl1 libglib2.0-0t64 ca-certificates \
    && rm -rf /var/lib/apt/lists/* && python3 -m venv /opt/venv
WORKDIR /app
COPY --from=src /src/backend/requirements.txt backend/requirements.txt
RUN pip install -r backend/requirements.txt
COPY --from=src /src/backend/app backend/app
COPY --from=src /src/scripts/start.sh scripts/start.sh
COPY --from=src /src/fixtures fixtures
COPY --from=web /web/dist frontend/dist
RUN (userdel -r ubuntu 2>/dev/null || true) && useradd -m -u 1000 app && mkdir -p /data && chown -R app:app /data /app
USER app
EXPOSE 7860
CMD ["bash", "scripts/start.sh"]
