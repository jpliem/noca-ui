#!/bin/bash
# Opens a NOCA UI that runs on another computer. Run it on your own computer; Ctrl-C disconnects, tasks continue.
# Usage: scripts/connect.sh user@server [desktop port on the server, default 6080] [desktop host, default 127.0.0.1]
set -euo pipefail
SERVER="${1:?Usage: connect.sh user@server [desktop port] [desktop host]}"
DESKTOP_PORT="${2:-6080}" DESKTOP_HOST="${3:-127.0.0.1}" PORT="${NOCA_UI_PORT:-8765}"

LINK="$(ssh "$SERVER" 'PATH="$HOME/.local/bin:$PATH" noca-ui --link')"
open_when_ready() {
  for _ in $(seq 60); do
    if curl -s -o /dev/null -m 3 "http://127.0.0.1:$PORT/"; then
      # On stdin, so that the key does not appear in the process list.
      python3 -c 'import sys, webbrowser; webbrowser.open(sys.stdin.read().strip())' <<<"$LINK"
      return
    fi
    sleep 1
  done
  echo "The NOCA UI does not answer. Is noca-ui running on $SERVER?" >&2
}
open_when_ready &

trap 'exit 0' INT TERM
while true; do
  ssh -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=4 \
    -L "127.0.0.1:$PORT:127.0.0.1:$PORT" -L "127.0.0.1:$DESKTOP_PORT:$DESKTOP_HOST:$DESKTOP_PORT" "$SERVER" || true
  echo "$(date +%T) connection closed, reconnecting" >&2
  sleep 3
done
