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
ANTIGRAVITY_MODE=""
INSTALL_DEPS=0
SKIP_DEPS=0
SKIP_SYSTEMD=0
SKIP_KEYBINDS=0
SKIP_HYPRCTL=0
UPGRADE_VENV=0

usage() {
  cat <<USAGE
Usage: $(basename "$0") [options]

Idempotent setup for $PLUGIN_ID:
  - Checks Arch/Wayland dependencies (grim, ydotool, tesseract, wl-clipboard, jq, python)
  - Ensures ydotool.service is active
  - Creates/updates external Python venv in \${XDG_DATA_HOME:-\$HOME/.local/share}/$PLUGIN_ID/venv
  - Configures Antigravity MCP + skill (standalone or bundled plugin)
  - Installs managed Hyprland kill-switch keybinds (SUPER + Y, SUPER + ALT + Y)

Options:
  -y, --yes                       Non-interactive defaults (antigravity-mode=standalone)
      --antigravity-mode MODE     One of: standalone, plugin, skip
      --install-deps              Install missing Arch packages via sudo pacman -S --needed
      --skip-deps                 Skip dependency check
      --skip-systemd              Skip ydotool.service check
      --skip-keybinds             Skip ~/.config/hypr/bindings.lua update
      --skip-hyprctl              Skip hyprctl reload / configerrors check
      --upgrade-venv              Reinstall hash-locked Python dependencies inside the venv
  -h, --help                      Show this help
USAGE
}

while (( $# > 0 )); do
  case "$1" in
    -y|--yes)
      ASSUME_YES=1
      shift
      ;;
    --antigravity-mode=*)
      ANTIGRAVITY_MODE="${1#*=}"
      shift
      ;;
    --antigravity-mode)
      [[ $# -ge 2 ]] || { echo "setup.sh: --antigravity-mode requires an argument" >&2; exit 2; }
      ANTIGRAVITY_MODE="$2"
      shift 2
      ;;
    --install-deps)
      INSTALL_DEPS=1
      shift
      ;;
    --skip-deps)
      SKIP_DEPS=1
      shift
      ;;
    --skip-systemd)
      SKIP_SYSTEMD=1
      shift
      ;;
    --skip-keybinds)
      SKIP_KEYBINDS=1
      shift
      ;;
    --skip-hyprctl)
      SKIP_HYPRCTL=1
      shift
      ;;
    --upgrade-venv)
      UPGRADE_VENV=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "setup.sh: unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ -n "$ANTIGRAVITY_MODE" ]]; then
  case "$ANTIGRAVITY_MODE" in
    standalone|plugin|skip) ;;
    *)
      echo "setup.sh: invalid --antigravity-mode '$ANTIGRAVITY_MODE' (expected standalone, plugin, or skip)" >&2
      exit 2
      ;;
  esac
fi

interactive() {
  [[ -t 0 && -t 1 ]]
}

confirm_prompt() {
  local prompt="$1"
  local default_yes="${2:-0}"
  if (( ASSUME_YES )); then
    return 0
  fi
  if ! interactive; then
    return 1
  fi
  local suffix="[y/N]"
  if (( default_yes )); then
    suffix="[Y/n]"
  fi
  local reply=""
  read -r -p "$prompt $suffix " reply || return 1
  case "$reply" in
    [Yy]|[Yy][Ee][Ss]) return 0 ;;
    [Nn]|[Nn][Oo]) return 1 ;;
    "") (( default_yes )) && return 0 || return 1 ;;
    *) return 1 ;;
  esac
}

backup_and_replace() {
  local src_tmp="$1"
  local target="$2"
  mkdir -p "$(dirname "$target")"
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

stage_system_package_plugin() {
  local src="$1"
  local dst="$HOME/.config/omarchy/plugins/$PLUGIN_ID"
  if [[ -d "$dst/.git" ]]; then
    echo "Existing git-managed Omarchy plugin found at $dst; leaving it untouched."
    PLUGIN_DIR="$dst"
    return 0
  fi
  echo "Staging Omarchy shell plugin from $src to $dst..."
  mkdir -p "$dst/i18n" "$dst/mcp" "$dst/scripts" "$dst/skills/hyprland-desktop/guides" "$dst/antigravity/assets"
  cp "$src/manifest.json" "$src/Panel.qml" "$src/StateModel.js" "$src/README.md" "$src/LICENSE" "$src/AGENTS.md" "$src/setup.sh" "$src/uninstall.sh" "$dst/"
  cp "$src/i18n/en.json" "$dst/i18n/en.json"
  cp "$src/mcp/server.py" "$src/mcp/test_server.py" "$src/mcp/requirements.txt" "$src/mcp/requirements.in" "$dst/mcp/"
  cp "$src/scripts/stop_agent.sh" "$src/scripts/reset_agent.sh" "$src/scripts/run_mcp.sh" "$dst/scripts/"
  cp "$src/skills/hyprland-desktop/SKILL.md" "$dst/skills/hyprland-desktop/SKILL.md"
  cp "$src/skills/hyprland-desktop/guides/_AUTHORING.md" "$dst/skills/hyprland-desktop/guides/_AUTHORING.md"
  cp "$src/antigravity/plugin.json" "$src/antigravity/mcp_config.json" "$dst/antigravity/"
  cp "$src/antigravity/assets/logo.svg" "$dst/antigravity/assets/logo.svg"
  chmod +x "$dst/setup.sh" "$dst/uninstall.sh" "$dst/scripts/stop_agent.sh" "$dst/scripts/reset_agent.sh" "$dst/scripts/run_mcp.sh"
  if command -v omarchy-plugin-validate >/dev/null 2>&1; then
    omarchy-plugin-validate "$dst"
  fi
  if command -v omarchy-shell >/dev/null 2>&1; then
    omarchy-shell shell rescanPlugins >/dev/null 2>&1 || true
  fi
  PLUGIN_DIR="$dst"
}

PLUGIN_DIR="$SCRIPT_DIR"
if [[ "$SCRIPT_DIR" == /usr/share/* && "$SCRIPT_DIR" != "$HOME/.config/omarchy/plugins/$PLUGIN_ID" ]]; then
  if (( ASSUME_YES )) || confirm_prompt "Install Omarchy shell plugin files to $HOME/.config/omarchy/plugins/$PLUGIN_ID?" 1; then
    stage_system_package_plugin "$SCRIPT_DIR"
  fi
fi

# 1. Dependency checks
if (( ! SKIP_DEPS )); then
  missing_pkgs=()
  command -v grim >/dev/null 2>&1 || missing_pkgs+=(grim)
  command -v ydotool >/dev/null 2>&1 || missing_pkgs+=(ydotool)
  if ! command -v tesseract >/dev/null 2>&1; then
    missing_pkgs+=(tesseract tesseract-data-eng)
  elif ! tesseract --list-langs 2>/dev/null | grep -qx 'eng'; then
    missing_pkgs+=(tesseract-data-eng)
  fi
  command -v wl-copy >/dev/null 2>&1 || missing_pkgs+=(wl-clipboard)
  command -v jq >/dev/null 2>&1 || missing_pkgs+=(jq)
  command -v python3 >/dev/null 2>&1 || missing_pkgs+=(python)

  if (( ${#missing_pkgs[@]} > 0 )); then
    echo "Missing required packages: ${missing_pkgs[*]}"
    if (( INSTALL_DEPS )); then
      if command -v pacman >/dev/null 2>&1; then
        sudo pacman -S --needed --noconfirm "${missing_pkgs[@]}"
      else
        echo "setup.sh: pacman not found; please install manually: ${missing_pkgs[*]}" >&2
        exit 1
      fi
    elif command -v pacman >/dev/null 2>&1 && interactive && (( ! ASSUME_YES )) && confirm_prompt "Install missing packages with sudo pacman -S --needed?" 1; then
      sudo pacman -S --needed "${missing_pkgs[@]}"
    else
      echo "Please install missing packages with:" >&2
      echo "  sudo pacman -S --needed ${missing_pkgs[*]}" >&2
      if ! command -v jq >/dev/null 2>&1 || ! command -v python3 >/dev/null 2>&1; then
        echo "setup.sh: jq and python3 are required to continue." >&2
        exit 1
      fi
    fi
  fi

  if ! command -v wtype >/dev/null 2>&1; then
    echo "Optional note: 'wtype' is not installed (only needed as fallback for non-ASCII typing)."
  fi
fi

command -v jq >/dev/null 2>&1 || { echo "setup.sh: 'jq' is required." >&2; exit 1; }
command -v python3 >/dev/null 2>&1 || { echo "setup.sh: 'python3' is required." >&2; exit 1; }

# 2. ydotool.service check
if (( ! SKIP_SYSTEMD )) && command -v systemctl >/dev/null 2>&1; then
  if ! systemctl --user is-active --quiet ydotool.service 2>/dev/null; then
    echo "User service ydotool.service is not active."
    if interactive && (( ! ASSUME_YES )) && confirm_prompt "Enable and start ydotool.service now?" 1; then
      systemctl --user enable --now ydotool.service || true
    elif (( ASSUME_YES )); then
      systemctl --user enable --now ydotool.service >/dev/null 2>&1 || \
        echo "Note: start ydotool.service in your user session with: systemctl --user enable --now ydotool.service"
    else
      echo "Start it with: systemctl --user enable --now ydotool.service"
    fi
  fi
fi

# 3. External Python venv (never inside $PLUGIN_DIR)
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
VENV_DIR="${AGENT_CONTROL_VENV_DIR:-$DATA_HOME/$PLUGIN_ID/venv}"
case "$VENV_DIR" in
  "$PLUGIN_DIR"|"$PLUGIN_DIR"/*)
    echo "setup.sh: refusing to create venv inside plugin directory ($VENV_DIR)" >&2
    exit 1
    ;;
esac

if [[ ! -x "$VENV_DIR/bin/python" ]]; then
  echo "Creating Python venv at $VENV_DIR..."
  mkdir -p "$(dirname "$VENV_DIR")"
  python3 -m venv "$VENV_DIR"
fi

REQ_FILE="$PLUGIN_DIR/mcp/requirements.txt"
REQ_STAMP="$VENV_DIR/.req_stamp"
if (( UPGRADE_VENV )); then
  echo "Syncing hash-locked Python dependencies in $VENV_DIR..."
  "$VENV_DIR/bin/python" -m pip install --require-hashes --no-deps --upgrade -r "$REQ_FILE"
  touch "$REQ_STAMP"
elif ! "$VENV_DIR/bin/python" -B -c "import fastmcp, PIL" >/dev/null 2>&1 || [[ ! -f "$REQ_STAMP" || "$REQ_FILE" -nt "$REQ_STAMP" ]]; then
  echo "Installing hash-locked Python dependencies into $VENV_DIR..."
  "$VENV_DIR/bin/python" -m pip install --require-hashes --no-deps -r "$REQ_FILE"
  touch "$REQ_STAMP"
else
  echo "Python venv already up to date at $VENV_DIR."
fi

# 4. Antigravity integration (standalone | plugin | skip)
if [[ -z "$ANTIGRAVITY_MODE" ]]; then
  if (( ASSUME_YES )) || ! interactive; then
    ANTIGRAVITY_MODE="standalone"
  else
    echo
    echo "Choose Antigravity integration mode:"
    echo "  1) standalone — register MCP in ~/.gemini/config/mcp_config.json + skill in ~/.gemini/config/skills/ (default)"
    echo "  2) plugin     — install bundled Antigravity plugin to ~/.gemini/config/plugins/agent-desktop-control/"
    echo "  3) skip       — do not modify Antigravity config"
    read -r -p "Selection [1/2/3] (default 1): " mode_choice || mode_choice="1"
    case "$mode_choice" in
      ""|1|standalone) ANTIGRAVITY_MODE="standalone" ;;
      2|plugin) ANTIGRAVITY_MODE="plugin" ;;
      3|skip) ANTIGRAVITY_MODE="skip" ;;
      *) echo "Invalid choice '$mode_choice', defaulting to standalone."; ANTIGRAVITY_MODE="standalone" ;;
    esac
  fi
fi

AGY_CONFIG_DIR="$HOME/.gemini/config"
STANDALONE_MCP="$AGY_CONFIG_DIR/mcp_config.json"
STANDALONE_SKILL_DIR="$AGY_CONFIG_DIR/skills/hyprland-desktop"
AGY_PLUGIN_DIR="$AGY_CONFIG_DIR/plugins/agent-desktop-control"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
USER_GUIDES_DIR="${AGENT_CONTROL_GUIDES_DIR:-$CONFIG_HOME/agent-desktop-control/guides}"

install_skill_tree() {
  local dest_skill_dir="$1"
  mkdir -p "$dest_skill_dir/guides"
  cp "$PLUGIN_DIR/skills/hyprland-desktop/SKILL.md" "$dest_skill_dir/SKILL.md"
  cp "$PLUGIN_DIR/skills/hyprland-desktop/guides/_AUTHORING.md" "$dest_skill_dir/guides/_AUTHORING.md"
}

migrate_and_bootstrap_user_guides() {
  mkdir -p "$USER_GUIDES_DIR"
  local -A pre_existing=()
  local f=""
  for f in "$USER_GUIDES_DIR"/*; do
    [[ -e "$f" ]] || continue
    pre_existing["$(basename "$f")"]=1
  done

  local src_dir="" g="" base="" dest=""
  for src_dir in "$AGY_PLUGIN_DIR/skills/hyprland-desktop/guides" "$STANDALONE_SKILL_DIR/guides"; do
    [[ -d "$src_dir" ]] || continue
    for g in "$src_dir"/*; do
      [[ -e "$g" ]] || continue
      base="$(basename "$g")"
      [[ "$base" == "_AUTHORING.md" ]] && continue
      [[ -n "${pre_existing[$base]+x}" ]] && continue
      dest="$USER_GUIDES_DIR/$base"
      if [[ ! -e "$dest" ]]; then
        cp -a "$g" "$dest"
        echo "Migrated user guide $base -> $dest"
      elif [[ "$g" -nt "$dest" ]]; then
        cp -a "$g" "$dest"
        echo "Updated migrated guide $base from newer legacy copy -> $dest"
      fi
    done
  done

  if [[ ! -f "$USER_GUIDES_DIR/INDEX.md" ]]; then
    python3 - "$USER_GUIDES_DIR" <<'PY'
import re
import sys
from pathlib import Path

guides_dir = Path(sys.argv[1])
rows = []
for p in sorted(guides_dir.glob("*.md")):
    if p.name in ("INDEX.md", "_AUTHORING.md"):
        continue
    text = p.read_text(encoding="utf-8", errors="replace")
    title = ""
    match_expr = ""
    for line in text.splitlines():
        s = line.strip()
        if not title and s.startswith("# "):
            title = s[2:].strip()
        m = re.match(r"^-\s*\*\*Match:\*\*\s*(.+)$", s)
        if m and not match_expr:
            match_expr = m.group(1).strip()
        if title and match_expr:
            break
    match_cell = match_expr or p.stem
    covers_cell = title or f"{p.stem} guide"
    rows.append(f"| [`{p.name}`]({p.name}) | {match_cell} | {covers_cell} |")

lines = [
    "# Context Guides Index",
    "",
    "| Guide | Match (app / domain / window) | Covers |",
    "|---|---|---|",
]
if rows:
    lines.extend(rows)
else:
    lines.append("| *(none yet)* | *(app / domain / window)* | *Add guides as `<slug>.md` in this folder* |")
lines.append("")
(guides_dir / "INDEX.md").write_text("\n".join(lines), encoding="utf-8")
PY
    echo "Created $USER_GUIDES_DIR/INDEX.md."
  fi
}

if [[ "$ANTIGRAVITY_MODE" == "standalone" ]]; then
  mkdir -p "$AGY_CONFIG_DIR"
  if [[ ! -f "$STANDALONE_MCP" ]]; then
    printf '{"mcpServers":{}}\n' > "$STANDALONE_MCP"
  fi
  tmp_mcp="$(mktemp "${STANDALONE_MCP}.XXXXXX")"
  jq \
    --arg cmd "$VENV_DIR/bin/python" \
    --arg srv "$PLUGIN_DIR/mcp/server.py" \
    --arg pid "$PLUGIN_ID" \
    '
      .mcpServers = (.mcpServers // {})
      | .mcpServers["hyprland-desktop"] = {
          "command": $cmd,
          "args": ["-B", $srv],
          "env": {
            "AGENT_CONTROL_PLUGIN_ID": $pid
          }
        }
    ' "$STANDALONE_MCP" > "$tmp_mcp"
  if backup_and_replace "$tmp_mcp" "$STANDALONE_MCP"; then
    echo "Updated $STANDALONE_MCP (registered hyprland-desktop)."
  else
    echo "$STANDALONE_MCP already up to date."
  fi

  migrate_and_bootstrap_user_guides
  install_skill_tree "$STANDALONE_SKILL_DIR"
  echo "Installed skill to $STANDALONE_SKILL_DIR (user guides live in $USER_GUIDES_DIR)."

  if [[ -d "$AGY_PLUGIN_DIR" ]]; then
    echo "Warning: bundled Antigravity plugin also exists at $AGY_PLUGIN_DIR; remove or disable it to avoid duplicate MCP/skill collisions." >&2
  fi
elif [[ "$ANTIGRAVITY_MODE" == "plugin" ]]; then
  migrate_and_bootstrap_user_guides
  mkdir -p "$AGY_PLUGIN_DIR/assets" "$AGY_PLUGIN_DIR/skills/hyprland-desktop/guides"
  cp "$PLUGIN_DIR/antigravity/plugin.json" "$AGY_PLUGIN_DIR/plugin.json"
  cp "$PLUGIN_DIR/antigravity/assets/logo.svg" "$AGY_PLUGIN_DIR/assets/logo.svg"
  cp "$PLUGIN_DIR/README.md" "$AGY_PLUGIN_DIR/README.md"
  install_skill_tree "$AGY_PLUGIN_DIR/skills/hyprland-desktop"
  echo "Installed bundled Antigravity plugin to $AGY_PLUGIN_DIR (user guides live in $USER_GUIDES_DIR)."

  tmp_plugin_mcp="$(mktemp "$AGY_PLUGIN_DIR/mcp_config.json.XXXXXX")"
  jq -n \
    --arg cmd "$VENV_DIR/bin/python" \
    --arg srv "$PLUGIN_DIR/mcp/server.py" \
    --arg pid "$PLUGIN_ID" \
    '{
      "mcpServers": {
        "hyprland-desktop": {
          "command": $cmd,
          "args": ["-B", $srv],
          "env": {
            "AGENT_CONTROL_PLUGIN_ID": $pid
          }
        }
      }
    }' > "$tmp_plugin_mcp"
  mv -f "$tmp_plugin_mcp" "$AGY_PLUGIN_DIR/mcp_config.json"

  # Remove colliding standalone MCP entry and standalone skill files (preserve user guides)
  if [[ -f "$STANDALONE_MCP" ]] && jq -e '.mcpServers["hyprland-desktop"] != null' "$STANDALONE_MCP" >/dev/null 2>&1; then
    tmp_mcp="$(mktemp "${STANDALONE_MCP}.XXXXXX")"
    jq 'del(.mcpServers["hyprland-desktop"])' "$STANDALONE_MCP" > "$tmp_mcp"
    if backup_and_replace "$tmp_mcp" "$STANDALONE_MCP"; then
      echo "Removed standalone hyprland-desktop entry from $STANDALONE_MCP to prevent collision."
    fi
  fi
  rm -f "$STANDALONE_SKILL_DIR/SKILL.md" "$STANDALONE_SKILL_DIR/guides/_AUTHORING.md"
  rmdir "$STANDALONE_SKILL_DIR/guides" 2>/dev/null || true
  rmdir "$STANDALONE_SKILL_DIR" 2>/dev/null || true
fi

# 5. Detect other agent harnesses (informational only)
detected_other=()
[[ -d "$HOME/.claude" ]] && detected_other+=("Claude Code (~/.claude)")
[[ -d "$HOME/.codex" ]] && detected_other+=("Codex (~/.codex)")
[[ -d "$HOME/.config/opencode" ]] && detected_other+=("OpenCode (~/.config/opencode)")
[[ -d "$HOME/.cursor" ]] && detected_other+=("Cursor (~/.cursor)")
if (( ${#detected_other[@]} > 0 )); then
  echo
  echo "Detected additional agent harnesses: ${detected_other[*]}"
  echo "To register hyprland-desktop MCP in another harness, point it at:"
  echo "  command: $VENV_DIR/bin/python"
  echo "  args:    [\"-B\", \"$PLUGIN_DIR/mcp/server.py\"]"
fi

# 6. Hyprland kill-switch keybinds
if (( ! SKIP_KEYBINDS )); then
  BINDINGS_FILE="$HOME/.config/hypr/bindings.lua"
  if confirm_prompt "Install managed kill-switch keybinds (SUPER+Y, SUPER+ALT+Y) in $BINDINGS_FILE?" 1; then
    mkdir -p "$(dirname "$BINDINGS_FILE")"
    [[ -f "$BINDINGS_FILE" ]] || : > "$BINDINGS_FILE"
    tmp_bindings="$(mktemp "${BINDINGS_FILE}.XXXXXX")"
    python3 - "$BINDINGS_FILE" "$tmp_bindings" "$PLUGIN_ID" "$PLUGIN_DIR" <<'PY'
import re
import sys
from pathlib import Path

src_path, dst_path, plugin_id, plugin_dir = sys.argv[1:]
content = Path(src_path).read_text(encoding="utf-8")

begin_marker = f"-- >>> {plugin_id} (managed by setup.sh) >>>"
end_marker = f"-- <<< {plugin_id} <<<"
block = (
    f"{begin_marker}\n"
    f'o.bind("SUPER + Y", "Stop desktop agent (kill-switch)", "{plugin_dir}/scripts/stop_agent.sh", {{ locked = true }})\n'
    f'o.bind("SUPER + ALT + Y", "Reset desktop agent", "{plugin_dir}/scripts/reset_agent.sh")\n'
    f"{end_marker}\n"
)

pattern = re.compile(
    re.escape(begin_marker) + r".*?" + re.escape(end_marker) + r"\n?",
    re.DOTALL,
)
if pattern.search(content):
    new_content = pattern.sub(lambda _m: block, content, count=1)
else:
    sep = "" if (not content or content.endswith("\n\n")) else ("\n" if content.endswith("\n") else "\n\n")
    new_content = content + sep + block

Path(dst_path).write_text(new_content, encoding="utf-8")
PY
    if backup_and_replace "$tmp_bindings" "$BINDINGS_FILE"; then
      echo "Updated kill-switch keybinds in $BINDINGS_FILE."
    else
      echo "Kill-switch keybinds in $BINDINGS_FILE already up to date."
    fi

    if (( ! SKIP_HYPRCTL )) && [[ -n "${HYPRLAND_INSTANCE_SIGNATURE:-}" ]] && command -v hyprctl >/dev/null 2>&1; then
      hyprctl reload >/dev/null
      cfg_errs="$(hyprctl configerrors 2>&1 || true)"
      if [[ -n "$cfg_errs" ]]; then
        echo "setup.sh: hyprctl configerrors reported errors:" >&2
        echo "$cfg_errs" >&2
        exit 1
      fi
      echo "Reloaded Hyprland configuration (zero config errors)."
    fi
  fi
fi

# 7. Validate plugin dir remains symlink-free and valid
if command -v omarchy-plugin-validate >/dev/null 2>&1; then
  omarchy-plugin-validate "$PLUGIN_DIR"
fi

echo
echo "Setup complete for $PLUGIN_ID!"
if [[ "$ANTIGRAVITY_MODE" == "standalone" ]]; then
  echo "Reload 'hyprland-desktop' in Antigravity MCP Servers if already running."
elif [[ "$ANTIGRAVITY_MODE" == "plugin" ]]; then
  echo "Antigravity plugin 'agent-desktop-control' is installed; skills & MCP tools load on your next turn."
fi
