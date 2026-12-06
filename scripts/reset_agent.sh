#!/usr/bin/env bash
set -u

PLUGIN_ID="${AGENT_CONTROL_PLUGIN_ID:-toastdevv.agent-desktop-control}"
if [[ -n "${AGENT_CONTROL_RUNTIME_DIR:-}" ]]; then
  RUNTIME_DIR="$AGENT_CONTROL_RUNTIME_DIR"
else
  RUNTIME_DIR="${XDG_RUNTIME_DIR:-/tmp}/agent-control"
fi

STOP_FILE="$RUNTIME_DIR/stop"
STATE_FILE="$RUNTIME_DIR/state.json"

mkdir -p -m 0700 "$RUNTIME_DIR"
chmod 0700 "$RUNTIME_DIR" 2>/dev/null || true

rm -f "$STOP_FILE"

now="$(date +%s)"
tmp_state="$(mktemp "$RUNTIME_DIR/.state.json.XXXXXX")" || exit 1
if ! printf '{"status":"armed","action":"idle","detail":"Ready","monitor":"","updated_at":%s}\n' "$now" > "$tmp_state"; then
  rm -f "$tmp_state"
  exit 1
fi
mv -f "$tmp_state" "$STATE_FILE"

if command -v omarchy-shell >/dev/null 2>&1; then
  omarchy-shell -q "$PLUGIN_ID" refresh >/dev/null 2>&1 || true
fi

if command -v omarchy-osd >/dev/null 2>&1; then
  omarchy-osd -i "󰚩" -m "Agent Armed" -d 1500 >/dev/null 2>&1 || true
fi
