#!/usr/bin/env bash
# DoomBox — Standalone TouchTunes-Style Local Hi-Fi Jukebox Launcher (Linux / macOS)
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${PORT:-8770}"
URL="http://127.0.0.1:${PORT}"

if ! python3 -c "import socket; s=socket.socket(); s.settimeout(0.4); s.connect(('127.0.0.1', ${PORT}))" 2>/dev/null; then
  nohup python3 "${APP_DIR}/run.py" --host 0.0.0.0 --port "${PORT}" "$@" >/tmp/doombox.log 2>&1 &
  for _ in $(seq 1 25); do
    if python3 -c "import socket; s=socket.socket(); s.settimeout(0.3); s.connect(('127.0.0.1', ${PORT}))" 2>/dev/null; then
      break
    fi
    sleep 0.2
  done
fi

for browser in chromium chromium-browser google-chrome google-chrome-stable brave-browser microsoft-edge; do
  if command -v "$browser" >/dev/null 2>&1; then
    exec "$browser" --app="${URL}" --window-size=1280,840 >/dev/null 2>&1 &
    exit 0
  fi
done

if command -v xdg-open >/dev/null 2>&1; then
  exec xdg-open "${URL}" >/dev/null 2>&1 &
elif command -v open >/dev/null 2>&1; then
  exec open "${URL}" >/dev/null 2>&1 &
else
  echo "DoomBox Jukebox running at: ${URL}"
fi
