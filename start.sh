#!/bin/sh
# Start the bgutil PO-token provider as a localhost-only sidecar, then the API.
# Render free tier runs a single container, so both live here. The provider
# must never be exposed publicly (unauthenticated) — bind 127.0.0.1 only.
set -e

POT_PORT="${POT_PORT:-4416}"
if [ -f /opt/bgutil/server/build/main.js ] && command -v node >/dev/null 2>&1; then
    node /opt/bgutil/server/build/main.js --port "$POT_PORT" --host 127.0.0.1 &
    POT_PID=$!
    # Wait briefly for the provider; if it fails, the API still starts and
    # yt-dlp simply runs without PO tokens (health shows pot_provider:false).
    i=0
    while [ "$i" -lt 30 ]; do
        if python3 -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:${POT_PORT}/ping', timeout=1)" 2>/dev/null; then
            echo "bgutil PO-token provider up on 127.0.0.1:${POT_PORT}"
            break
        fi
        kill -0 "$POT_PID" 2>/dev/null || { echo "bgutil provider exited early"; break; }
        i=$((i + 1))
        sleep 1
    done
else
    echo "bgutil PO-token provider not present; continuing without it"
fi

exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-10000}"
