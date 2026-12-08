# Agent Desktop Control (`toastdevv.agent-desktop-control`)

Give AI coding agents safe, human-like control over your **Hyprland (Wayland)** desktop on **Omarchy Quattro** — backed by an always-visible top-bar indicator and an instant hardware kill-switch. It pairs a Python FastMCP stdio server (`hyprland-desktop`) with a native Omarchy shell bar widget so you can watch what the agent is doing and halt it with a single keystroke or click.

![Agent Desktop Control preview](preview.png)

---

## Preview

Watch the agent open Omawrite on a clear workspace and type `"Hello from Gemini!"` with smooth human-like cursor motion and typing cadence:

<video src="preview.mp4" controls muted playsinline width="100%"></video>

> If your Markdown viewer does not render inline HTML video, you can [open `preview.mp4` directly](preview.mp4).

---

## Why Use It?

- **Instant Hardware Kill-Switch (`SUPER + Y`):** Bound with `{ locked = true }` so it works even when your screen is locked. Engaging the kill-switch creates a runtime lockfile, terminates active `ydotool`/`wtype` input processes, guarantees mouse button release on drags, and aborts any running MCP input call with `ABORTED_BY_USER`.
- **Native Omarchy Quattro Bar Widget:** Event-driven updates via `omarchy-shell` IPC (zero background polling when idle). Left-click opens a status & control popup; right-click toggles Halt/Arm immediately.
- **Background Workspace Capture (`grim -T`):** Inspect windows or OCR text on inactive workspaces without switching focus or interrupting your active work.
- **OCR Targeting & Single-Turn Macros:** Locate UI elements by visible text (`find_text`, `click_text` via `tesseract`) and batch multi-step click/drag/type/key/scroll sequences (`run_actions`) with optional verification screenshots and coordinate grids.
- **Wayland / `fcitx5` / Chromium-Safe Input:** Uses `ydotool` kernel `uinput` for reliable ASCII typing (`-`, `.`, punctuation) in Brave/Chromium under `fcitx5`, `ydotool key` evdev keycodes for chords/navigation, and smart `wl-copy` paste (`Ctrl+Shift+V` in terminals, `Ctrl+V` elsewhere).
- **Clean, Update-Safe Plugin Layout:** Zero symlinks inside `~/.config/omarchy/plugins/`. The Python virtualenv lives externally under `~/.local/share/toastdevv.agent-desktop-control/venv`, so `omarchy plugin validate` and `omarchy plugin update` work out of the box.

---

## Quick Start (Omarchy — 2 Commands)

```bash
omarchy plugin add https://github.com/toastdevv/agent-desktop-control.git --enable
~/.config/omarchy/plugins/toastdevv.agent-desktop-control/setup.sh
```

`setup.sh` is interactive by default (or pass `--yes` for non-interactive defaults) and safe to re-run anytime. It:
1. Checks required system packages and `ydotool.service`.
2. Creates an isolated Python venv at `~/.local/share/toastdevv.agent-desktop-control/venv` and installs `fastmcp` and `Pillow`.
3. Configures your AI agent harness (Antigravity standalone MCP + skill, or the bundled Antigravity plugin) while preserving any personal guides in `guides/`.
4. Adds a managed keybind block (`SUPER + Y` and `SUPER + ALT + Y`) to `~/.config/hypr/bindings.lua` and reloads Hyprland (`hyprctl reload` + `hyprctl configerrors`).

### Useful `setup.sh` Flags

| Flag | Purpose |
|---|---|
| `-y`, `--yes` | Run non-interactively using `standalone` Antigravity mode |
| `--antigravity-mode=standalone\|plugin\|skip` | Choose how Antigravity loads the MCP server and skill |
| `--install-deps` | Install missing Arch packages automatically via `sudo pacman -S --needed` |
| `--skip-keybinds` | Do not modify `~/.config/hypr/bindings.lua` |
| `--upgrade-venv` | Upgrade Python packages inside the external venv |

---

## Prerequisites

On Omarchy / Arch Linux, `setup.sh` checks for the following packages (and can install missing ones via `pacman`):

| Package | Role |
|---|---|
| `grim` | Monitor, region, and `grim -T` window/workspace screenshots |
| `ydotool` | Kernel `uinput` pointer movement, clicks, scrolling, and ASCII/key input |
| `tesseract` + `tesseract-data-eng` | Local OCR for `find_text` and `click_text` |
| `wl-clipboard` | Wayland clipboard copy/restore for `paste_text` |
| `jq`, `python`, `bash` | Manifest parsing, JSON config merging, and MCP runtime |
| `wtype` *(optional)* | Fallback for typing non-ASCII Unicode characters |

Make sure the user `ydotool` daemon is enabled and running in your session:

```bash
systemctl --user enable --now ydotool.service
```

---

## Using the Bar Widget & Kill-Switch

| Action | Shortcut / Widget | Result |
|---|---|---|
| **Halt agent** | `SUPER + Y` *(works even when locked)* or **Right-click** bar widget | Creates `stop` lockfile, kills active `ydotool`/`wtype`, sets bar badge to `HALT` |
| **Reset & arm** | `SUPER + ALT + Y` or **Right-click** bar widget while halted | Removes `stop` lockfile and returns bar widget to `Armed` |
| **Status & controls** | **Left-click** bar widget | Opens popup showing status, active monitor, setup readiness, and Stop/Reset buttons |

Runtime state is stored with `0700` permissions in `${XDG_RUNTIME_DIR:-/tmp}/agent-control/` (`stop` and atomic `state.json`).

### Environment Overrides

- `AGENT_CONTROL_RUNTIME_DIR`: Override the runtime state directory (defaults to `${XDG_RUNTIME_DIR:-/tmp}/agent-control`).
- `AGENT_CONTROL_PLUGIN_ID`: Override the Omarchy shell IPC target ID (defaults to `toastdevv.agent-desktop-control`).
- `AGENT_CONTROL_VENV_DIR`: Override the external virtualenv path (defaults to `${XDG_DATA_HOME:-$HOME/.local/share}/toastdevv.agent-desktop-control/venv`).

---

## Connecting Your AI Agent

### Antigravity (Standalone vs. Bundled Plugin Mode)

`setup.sh` supports two collision-free setups (and never edits `~/.gemini/config/config.json`):

1. **Standalone mode (`--antigravity-mode=standalone`, default):**
   - Registers `hyprland-desktop` in `~/.gemini/config/mcp_config.json` (preserving all existing MCP servers).
   - Installs the runbook to `~/.gemini/config/skills/hyprland-desktop/SKILL.md`.
2. **Bundled Antigravity plugin mode (`--antigravity-mode=plugin`):**
   - Installs `antigravity/plugin.json`, `antigravity/assets/logo.svg`, resolved `mcp_config.json`, and `skills/hyprland-desktop/` into `~/.gemini/config/plugins/agent-desktop-control/`.
   - Migrates any existing personal guides and removes colliding standalone entries so you can enable or disable the entire bundle from Antigravity's Customizations page.

After running `setup.sh` (or updating the server), reload `hyprland-desktop` under **Additional Options (`...`) → MCP Servers** in Antigravity if a session is already running.

### Other MCP Clients (Claude Code, Codex, OpenCode, Cursor)

Point any stdio-compatible MCP client to the external Python venv with `-B` (or to `scripts/run_mcp.sh`):

```json
{
  "mcpServers": {
    "hyprland-desktop": {
      "command": "/home/<user>/.local/share/toastdevv.agent-desktop-control/venv/bin/python",
      "args": [
        "-B",
        "/home/<user>/.config/omarchy/plugins/toastdevv.agent-desktop-control/mcp/server.py"
      ],
      "env": {
        "AGENT_CONTROL_PLUGIN_ID": "toastdevv.agent-desktop-control"
      }
    }
  }
}
```

### App-Specific Context Guides (`guides/`)

If you automate recurring apps or sites (e.g. CAD tools, web math forms, editors), you can drop reusable markdown playbooks into `guides/<slug>.md` inside your installed skill directory following [`skills/hyprland-desktop/guides/_AUTHORING.md`](skills/hyprland-desktop/guides/_AUTHORING.md). Re-running `setup.sh` and `uninstall.sh` (without `--purge`) automatically preserves your personal guides.

---

## Available MCP Tools (`v1.6.0`)

| Category | Tools | What They Do |
|---|---|---|
| **Inspection & Capture** | `get_desktop_state`, `list_windows`, `screenshot`, `find_text` | Read active window/monitors/staleness, list windows by focus history, capture monitors/regions/inactive workspaces (`grim -T`) with optional `grid=True`, and locate UI text via OCR |
| **Window Navigation** | `switch_workspace`, `focus_window` | Focus monitors, workspaces, or windows by address/class/title via Hyprland Lua dispatch |
| **Pointer & Keyboard** | `move_and_click`, `drag`, `scroll`, `click_and_type`, `type_text`, `paste_text`, `press_key`, `hotkey` | Smooth Bezier cursor motion, safe `try/finally` drag release, uinput typing, smart terminal/GUI clipboard paste, and evdev/Hyprland key chords |
| **Batch Macros** | `run_actions` | Chain `click`, `click_text`, `drag`, `type`, `paste`, `key`, `hotkey`, `scroll`, `sleep`, `switch_workspace`, and `focus_window` in one MCP turn with optional verification screenshot |

---

## Alternative Install: Arch Linux / AUR (`PKGBUILD`)

A [`packaging/PKGBUILD`](packaging/PKGBUILD) is provided for system-wide installation of the plugin assets and Arch dependencies:

```bash
git clone https://github.com/toastdevv/agent-desktop-control.git
cd agent-desktop-control/packaging
makepkg -si
agent-desktop-control-setup
```

Once published on AUR, Arch users can install with an AUR helper (e.g. `yay -S agent-desktop-control && agent-desktop-control-setup`).

---

## Updating & Uninstalling

### Update

```bash
omarchy plugin update toastdevv.agent-desktop-control
~/.config/omarchy/plugins/toastdevv.agent-desktop-control/setup.sh --yes --upgrade-venv
```

### Uninstall

```bash
~/.config/omarchy/plugins/toastdevv.agent-desktop-control/uninstall.sh
omarchy plugin remove toastdevv.agent-desktop-control
```

Your custom guides under `guides/` are preserved unless you pass `--purge` to `uninstall.sh`.

---

## Troubleshooting & Safety Notes

- **`ydotool` fails or types nothing:** Confirm `ydotool.service` is running (`systemctl --user status ydotool.service`) and `/run/user/$UID/.ydotool_socket` exists.
- **`get_desktop_state()` reports `server.stale: true`:** Reload `hyprland-desktop` in your MCP client so it restarts against the updated `mcp/server.py`.
- **Single-seat Hyprland boundary:** Background *capture and OCR* on inactive workspaces works via `grim -T` without stealing focus (note: silently spawned windows may need one visit first to render a frame). Live mouse and keyboard input share Hyprland's single `wl_seat` cursor and focus.
- **Widget shows *"MCP runtime not configured"*:** Run `~/.config/omarchy/plugins/toastdevv.agent-desktop-control/setup.sh` to create the external Python venv.

---

## Development & Testing

Run the full mocked + `fastmcp.Client` + stdio JSON-RPC + `StateModel.js` + QML/script parity test suite (zero live desktop input):

```bash
~/.local/share/toastdevv.agent-desktop-control/venv/bin/python -B mcp/test_server.py -v
omarchy plugin validate .
omarchy agent look plugin .
```

See [`AGENTS.md`](AGENTS.md) for architecture invariants and contribution guidelines.

## License

[MIT](LICENSE)
