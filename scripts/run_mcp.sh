#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
PLUGIN_DIR="$(dirname "$SCRIPT_DIR")"
PLUGIN_ID="${AGENT_CONTROL_PLUGIN_ID:-toastdevv.agent-desktop-control}"
VENV_DIR="${AGENT_CONTROL_VENV_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/$PLUGIN_ID/venv}"
VENV_PY="$VENV_DIR/bin/python"

if [[ ! -x "$VENV_PY" ]]; then
  echo "agent-desktop-control: Python venv not found at $VENV_PY. Run $PLUGIN_DIR/setup.sh first." >&2
  exit 1
fi

export AGENT_CONTROL_PLUGIN_ID="$PLUGIN_ID"
exec "$VENV_PY" -B "$PLUGIN_DIR/mcp/server.py" "$@"
