#!/usr/bin/env bash
# Start a dedicated loopback OpenCode v2 server for qviendo.
# Default: normal data dir (~/.local/share/opencode) because the opencode-go
# OAuth credential refresh currently lives in its DB; --tmpfs moves DB/WAL/
# sessions to /dev/shm/qviendo-opencode but OAuth model calls fail with 401
# (see docs/opencode-p0.md). Minimal profile: contrib/opencode (no MCP/plugins).
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOST="${QVIENDO_OPENCODE_HOST:-127.0.0.1}"
PORT="${QVIENDO_OPENCODE_PORT:-4096}"
USE_TMPFS=0
if [ "${1:-}" = "--tmpfs" ] || [ -n "${QVIENDO_OPENCODE_TMPFS:-}" ]; then
  USE_TMPFS=1
fi
TMPFS_HOME="${QVIENDO_OPENCODE_TMPFS:-/dev/shm/qviendo-opencode}"

if [ "$USE_TMPFS" -eq 1 ]; then
  mkdir -p "$TMPFS_HOME/opencode"
  chmod 700 "$TMPFS_HOME" "$TMPFS_HOME/opencode" || true
  AUTH_SRC="$HOME/.local/share/opencode/auth.json"
  if [ -e "$AUTH_SRC" ] && [ ! -e "$TMPFS_HOME/opencode/auth.json" ] && [ ! -L "$TMPFS_HOME/opencode/auth.json" ]; then
    ln -s "$AUTH_SRC" "$TMPFS_HOME/opencode/auth.json"
  fi
  export XDG_DATA_HOME="$TMPFS_HOME"
  echo "# WARNING: --tmpfs puts DB/WAL in $TMPFS_HOME but OAuth model calls may fail 401 (see docs/opencode-p0.md)" >&2
fi

export OPENCODE_CONFIG="$REPO/contrib/opencode/qviendo.json"
export OPENCODE_CONFIG_DIR="$REPO/contrib/opencode"
echo "# qviendo dedicated opencode: http://$HOST:$PORT" >&2
exec opencode serve --hostname "$HOST" --port "$PORT"
