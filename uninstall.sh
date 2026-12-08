#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
MANIFEST_PATH="$SCRIPT_DIR/manifest.json"
PLUGIN_ID="${AGENT_CONTROL_PLUGIN_ID:-toastdevv.agent-desktop-control}"
if [[ -f "$MANIFEST_PATH" ]] && command -v jq >/dev/null 2>&1; then
  parsed_id="$(jq -r '.id // empty' "$MANIFEST_PATH" 2>/dev/null || true)"
  if [[ -n "$parsed_id" ]]; then
    PLUGIN_ID="$parsed_id"
  fi
fi

ASSUME_YES=0
PURGE=0
SKIP_HYPRCTL=0

usage() {
  cat <<USAGE
Usage: $(basename "$0") [options]

Cleanly reverses setup.sh for $PLUGIN_ID:
  - Removes 'hyprland-desktop' from ~/.gemini/config/mcp_config.json (with backup)
  - Removes installed SKILL.md and _AUTHORING.md (preserves user guides in ~/.config/agent-desktop-control/guides/ unless --purge)
  - Removes bundled Antigravity plugin if present (preserves user guides unless --purge)
  - Removes managed keybind block from ~/.config/hypr/bindings.lua
  - Removes external Python venv and runtime state files

Options:
  -y, --yes         Non-interactive confirmation
      --purge       Also delete user-authored guides in ~/.config/agent-desktop-control/guides/
      --skip-hyprctl  Skip hyprctl reload / configerrors check
  -h, --help        Show this help
USAGE
}

while (( $# > 0 )); do
  case "$1" in
    -y|--yes)
      ASSUME_YES=1
      shift
      ;;
    --purge)
      PURGE=1
      shift
      ;;
    --skip-hyprctl)
      SKIP_HYPRCTL=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "uninstall.sh: unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

interactive() {
  [[ -t 0 && -t 1 ]]
}

if (( ! ASSUME_YES )); then
  if ! interactive; then
    echo "uninstall.sh: refusing to run non-interactively without --yes" >&2
    exit 1
  fi
  read -r -p "Remove MCP config, skill files, keybinds, and venv for $PLUGIN_ID? [y/N] " reply || exit 1
  case "$reply" in
    [Yy]|[Yy][Ee][Ss]) ;;
    *) echo "Aborted."; exit 0 ;;
  esac
fi

backup_and_replace() {
  local src_tmp="$1"
  local target="$2"
  if [[ -f "$target" ]]; then
    if cmp -s "$src_tmp" "$target"; then
      rm -f "$src_tmp"
      return 1
    fi
    local bak="${target}.bak.$(date +%s)"
    cp -p "$target" "$bak"
    echo "Backed up $target -> $bak"
  fi
  mv -f "$src_tmp" "$target"
  return 0
}

AGY_CONFIG_DIR="$HOME/.gemini/config"
STANDALONE_MCP="$AGY_CONFIG_DIR/mcp_config.json"
STANDALONE_SKILL_DIR="$AGY_CONFIG_DIR/skills/hyprland-desktop"
AGY_PLUGIN_DIR="$AGY_CONFIG_DIR/plugins/agent-desktop-control"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
USER_GUIDES_DIR="${AGENT_CONTROL_GUIDES_DIR:-$CONFIG_HOME/agent-desktop-control/guides}"

rescue_legacy_guides() {
  local legacy_dir="$1"
  [[ -d "$legacy_dir" ]] || return 0
  local g="" base="" dest=""
  for g in "$legacy_dir"/*; do
    [[ -e "$g" ]] || continue
    base="$(basename "$g")"
    [[ "$base" == "_AUTHORING.md" ]] && continue
    mkdir -p "$USER_GUIDES_DIR"
    dest="$USER_GUIDES_DIR/$base"
    if [[ ! -e "$dest" ]]; then
      cp -a "$g" "$dest"
      echo "Preserved legacy guide $base -> $dest"
    fi
  done
}

# 1. Remove standalone MCP entry
if [[ -f "$STANDALONE_MCP" ]] && command -v jq >/dev/null 2>&1; then
  if jq -e '.mcpServers["hyprland-desktop"] != null' "$STANDALONE_MCP" >/dev/null 2>&1; then
    tmp_mcp="$(mktemp "${STANDALONE_MCP}.XXXXXX")"
    jq 'del(.mcpServers["hyprland-desktop"])' "$STANDALONE_MCP" > "$tmp_mcp"
    if backup_and_replace "$tmp_mcp" "$STANDALONE_MCP"; then
      echo "Removed hyprland-desktop from $STANDALONE_MCP."
    fi
  fi
fi

# 2. Remove standalone skill files (rescuing any legacy guides unless --purge)
if [[ -d "$STANDALONE_SKILL_DIR" ]]; then
  if (( PURGE )); then
    rm -rf "$STANDALONE_SKILL_DIR"
    echo "Purged $STANDALONE_SKILL_DIR."
  else
    rescue_legacy_guides "$STANDALONE_SKILL_DIR/guides"
    rm -f "$STANDALONE_SKILL_DIR/SKILL.md" "$STANDALONE_SKILL_DIR/guides/_AUTHORING.md"
    rmdir "$STANDALONE_SKILL_DIR/guides" 2>/dev/null || true
    rmdir "$STANDALONE_SKILL_DIR" 2>/dev/null || true
    if [[ -d "$STANDALONE_SKILL_DIR/guides" ]]; then
      echo "Left legacy files in $STANDALONE_SKILL_DIR/guides."
    fi
  fi
fi

# 3. Remove bundled Antigravity plugin (rescuing any legacy guides unless --purge)
if [[ -d "$AGY_PLUGIN_DIR" ]]; then
  if (( ! PURGE )); then
    rescue_legacy_guides "$AGY_PLUGIN_DIR/skills/hyprland-desktop/guides"
  fi
  rm -rf "$AGY_PLUGIN_DIR"
  echo "Removed bundled Antigravity plugin at $AGY_PLUGIN_DIR."
fi

# 3b. Handle user guides directory (~/.config/agent-desktop-control/guides)
if [[ -d "$USER_GUIDES_DIR" ]]; then
  if (( PURGE )); then
    rm -rf "$USER_GUIDES_DIR"
    rmdir "$(dirname "$USER_GUIDES_DIR")" 2>/dev/null || true
    echo "Purged user guides in $USER_GUIDES_DIR."
  else
    echo "Preserved user guides in $USER_GUIDES_DIR."
  fi
fi

# 4. Remove managed Hyprland keybind block
BINDINGS_FILE="$HOME/.config/hypr/bindings.lua"
if [[ -f "$BINDINGS_FILE" ]] && command -v python3 >/dev/null 2>&1; then
  tmp_bindings="$(mktemp "${BINDINGS_FILE}.XXXXXX")"
  python3 - "$BINDINGS_FILE" "$tmp_bindings" "$PLUGIN_ID" <<'PY'
import re
import sys
from pathlib import Path

src_path, dst_path, plugin_id = sys.argv[1:]
content = Path(src_path).read_text(encoding="utf-8")
begin_marker = f"-- >>> {plugin_id} (managed by setup.sh) >>>"
end_marker = f"-- <<< {plugin_id} <<<"
pattern = re.compile(
    r"\n?" + re.escape(begin_marker) + r".*?" + re.escape(end_marker) + r"\n?",
    re.DOTALL,
)
new_content = pattern.sub("\n", content)
if new_content != content:
    new_content = new_content.rstrip("\n") + "\n" if new_content.strip() else ""
Path(dst_path).write_text(new_content, encoding="utf-8")
PY
  if backup_and_replace "$tmp_bindings" "$BINDINGS_FILE"; then
    echo "Removed managed keybind block from $BINDINGS_FILE."
    if (( ! SKIP_HYPRCTL )) && [[ -n "${HYPRLAND_INSTANCE_SIGNATURE:-}" ]] && command -v hyprctl >/dev/null 2>&1; then
      hyprctl reload >/dev/null
      cfg_errs="$(hyprctl configerrors 2>&1 || true)"
      if [[ -n "$cfg_errs" ]]; then
        echo "uninstall.sh: hyprctl configerrors reported errors:" >&2
        echo "$cfg_errs" >&2
        exit 1
      fi
    fi
  fi
fi

# 5. Remove external venv & data directory
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
DATA_DIR="$DATA_HOME/$PLUGIN_ID"
if [[ -d "$DATA_DIR" ]]; then
  rm -rf "$DATA_DIR"
  echo "Removed $DATA_DIR."
fi

# 6. Clean runtime state
if [[ -n "${AGENT_CONTROL_RUNTIME_DIR:-}" ]]; then
  RUNTIME_DIR="$AGENT_CONTROL_RUNTIME_DIR"
else
  RUNTIME_DIR="${XDG_RUNTIME_DIR:-/tmp}/agent-control"
fi
rm -f "$RUNTIME_DIR/stop" "$RUNTIME_DIR/state.json"
rmdir "$RUNTIME_DIR" 2>/dev/null || true

echo
echo "Uninstall complete."
echo "If installed as an Omarchy shell plugin, remove it from the shell with:"
echo "  omarchy plugin remove $PLUGIN_ID"
