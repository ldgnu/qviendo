#!/usr/bin/env bash
# Start a dedicated loopback OpenCode v2 server for qviendo.
# Uses the PRIVATE data dir (~/.local/share/qviendo/opencode-data via
# XDG_DATA_HOME, mode 0700) and silently imports the existing OAuth credential
# with `python3 -m qviendo.opencode_server --provision` (opencode auth export
# --standalone -> auth import --standalone; never prints/logs secrets).
#
# Usage:
#   scripts/opencode-dedicated.sh            # provision (silent) + serve
#   scripts/opencode-dedicated.sh --provision # only provision, exit
#   scripts/opencode-dedicated.sh --cleanup   # WAL cleanup/vacuum private DB, exit
# See docs/opencode-privacy.md.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOST="${QVIENDO_OPENCODE_HOST:-127.0.0.1}"
PORT="${QVIENDO_OPENCODE_PORT:-4096}"
DATA_HOME="${QVIENDO_OPENCODE_DATA_HOME:-$HOME/.local/share/qviendo/opencode-data}"

export XDG_DATA_HOME="$DATA_HOME"
mkdir -p "$DATA_HOME/opencode"
chmod 700 "$DATA_HOME" "$DATA_HOME/opencode" 2>/dev/null || true

# Loopback API password for the dedicated server (never printed).
if [ -z "${OPENCODE_PASSWORD:-}" ]; then
  OPENCODE_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
fi
export OPENCODE_PASSWORD

case "${1:-}" in
  --provision)
    PYTHONPATH="$REPO/src${PYTHONPATH:+:$PYTHONPATH}" python3 -m qviendo.opencode_server --provision >/dev/null
    echo "# private opencode data dir provisioned: $DATA_HOME" >&2
    exit 0
    ;;
  --cleanup)
    PYTHONPATH="$REPO/src${PYTHONPATH:+:$PYTHONPATH}" python3 -m qviendo.opencode_server --cleanup
    exit 0
    ;;
esac

# Silent credential provisioning (no secret output). Fail if needed credentials cannot be synced.
PYTHONPATH="$REPO/src${PYTHONPATH:+:$PYTHONPATH}" python3 -m qviendo.opencode_server --provision >/dev/null

export OPENCODE_CONFIG="$REPO/contrib/opencode/qviendo.json"
export OPENCODE_CONFIG_DIR="$REPO/contrib/opencode"
echo "# qviendo dedicated opencode: http://$HOST:$PORT (private data dir)" >&2
exec opencode serve --hostname "$HOST" --port "$PORT" --log-level none
