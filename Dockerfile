# ---- Stage 1: build the bgutil PO-token provider (Node server) ----
# https://github.com/Brainicism/bgutil-ytdlp-pot-provider (pinned 2.0.2)
FROM node:22-slim AS bgutil
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates python3 make g++ \
    && rm -rf /var/lib/apt/lists/*
RUN git clone --depth 1 --branch 2.0.2 \
        https://github.com/Brainicism/bgutil-ytdlp-pot-provider.git /bgutil \
    && cd /bgutil/server \
    && npm ci \
    && npx tsc \
    && npm prune --omit=dev

# ---- Stage 2: Y Downloader API + PO-token sidecar in one container ----
# Render free tier = one service, so the provider runs beside the API on
# 127.0.0.1:4416 (see start.sh). Never expose that port publicly.
FROM python:3.12-slim

# ffmpeg merges video+audio and makes MP3; canvas (bgutil dep) needs a few libs
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ffmpeg ca-certificates libcairo2 libpango-1.0-0 libjpeg62-turbo libgif7 librsvg2-2 \
    && rm -rf /var/lib/apt/lists/*

# Node runtime + built provider from stage 1
COPY --from=bgutil /usr/local/bin/node /usr/local/bin/node
COPY --from=bgutil /bgutil/server /opt/bgutil/server

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY start.sh ./start.sh
RUN chmod +x ./start.sh

ENV PYTHONUNBUFFERED=1 PORT=10000 \
    POT_PROVIDER_URL=http://127.0.0.1:4416
EXPOSE 10000
# Render sets $PORT; start.sh launches the PO-token sidecar then uvicorn.
CMD ["./start.sh"]
