# hyprland-desktop-mcp (`toastdevv.agent-desktop-control`)

Local Python FastMCP stdio server providing OS-level Hyprland (Wayland) desktop control on Omarchy Quattro, packaged together with its Omarchy shell bar widget, Antigravity plugin bundle, and Arch `PKGBUILD`.

## Repository Layout & External Pointers
- **Omarchy shell bar widget (repo root):** `manifest.json`, `Panel.qml`, `StateModel.js`, `i18n/en.json` — installed to `~/.config/omarchy/plugins/toastdevv.agent-desktop-control/` and enabled in `~/.config/omarchy/shell.json`. Reads `${XDG_RUNTIME_DIR:-/tmp}/agent-control/{stop,state.json}` (overridable via `AGENT_CONTROL_RUNTIME_DIR`), refreshed via `omarchy-shell -q toastdevv.agent-desktop-control refresh` (overridable via `AGENT_CONTROL_PLUGIN_ID`).
- **MCP server:** `mcp/server.py`, `mcp/test_server.py`, `mcp/requirements.txt`. Disk screenshot outputs (`save_path`/`save_dir`) are confined to `CAPTURE_DIR` (`${XDG_CACHE_HOME:-$HOME/.cache}/agent-desktop-control/captures`, overridable via `AGENT_CONTROL_CAPTURE_DIR`) and preserve existing files unless `AGENT_CONTROL_ALLOW_OVERWRITE=1` is set.
- **Kill-switch & launcher scripts:** `scripts/stop_agent.sh`, `scripts/reset_agent.sh`, `scripts/run_mcp.sh`.
- **Consumer skill:** `skills/hyprland-desktop/SKILL.md` and `skills/hyprland-desktop/guides/_AUTHORING.md` (both upstream-owned). Personal app/site user guides and `INDEX.md` live outside the repo and skill tree in `~/.config/agent-desktop-control/guides/` (overridable via `AGENT_CONTROL_GUIDES_DIR`). Never commit personal guides to this repository. Keep Section 6 tool signatures and frontmatter version in sync with `mcp/server.py`.
- **Bundled Antigravity plugin & Arch packaging:** `antigravity/{plugin.json,mcp_config.json,assets/logo.svg}` and `packaging/{PKGBUILD,agent-desktop-control.install}`.
- **Installers:** `setup.sh` and `uninstall.sh` manage the external venv (`${XDG_DATA_HOME:-$HOME/.local/share}/toastdevv.agent-desktop-control/venv`), Antigravity config (`~/.gemini/config/mcp_config.json` + `~/.gemini/config/skills/hyprland-desktop/` OR `~/.gemini/config/plugins/agent-desktop-control/`), personal guide migration/index bootstrapping (`~/.config/agent-desktop-control/guides/`), and managed Hyprland keybinds (`~/.config/hypr/bindings.lua`).

## Development & Verification Commands
- **External Python runtime:** `${XDG_DATA_HOME:-$HOME/.local/share}/toastdevv.agent-desktop-control/venv/bin/python -B` (FastMCP + Pillow; always pass `-B` so `__pycache__/` is not created in the plugin directory).
- **Test suite (mocked + FastMCP Client + stdio JSON-RPC + StateModel.js + QML/script/parity checks, zero live desktop input):**
  ```bash
  ~/.local/share/toastdevv.agent-desktop-control/venv/bin/python -B mcp/test_server.py -v
  ```
- **Omarchy plugin validation & visual render check:**
  ```bash
  omarchy plugin validate .
  omarchy agent look plugin .
  omarchy agent look plugin . --set agentState=active
  omarchy agent look plugin . --set agentState=halted
  ```
- **Read-only live check:** Observe via `server.get_desktop_state()`, `server.list_foreign_toplevels()`, or read-only `server.screenshot(...)` without switching workspaces or firing live pointer/keyboard input unless the user explicitly asks for a live desktop test.
- **Reload notice:** Modifying `mcp/server.py` makes any already-running Antigravity MCP process report `server.stale: true` in `get_desktop_state()`; remind the user to reload `hyprland-desktop` in Antigravity after changes.

## Platform & Architecture Invariants
- **Zero symlinks outside `.git/`:** Both `omarchy plugin validate` and `omarchy plugin update` reject any symlink inside the plugin folder. Keep the Python venv outside the repo/plugin directory.
- **Omarchy Quattro Hyprland Lua dispatch:** Classic dispatchers (`hyprctl dispatch movecursor ...`, `hyprctl dispatch workspace 1`) fail with exit status 7. Dispatch Lua expressions over `$XDG_RUNTIME_DIR/hypr/$HYPRLAND_INSTANCE_SIGNATURE/.socket.sock`: `hl.dsp.cursor.move({ x = ..., y = ... })`, `hl.dsp.focus({ workspace = ... | monitor = ... | window = ... })`, and `hl.dsp.send_key_state(...)` down/up pairs (avoid `send_shortcut`, which can stick modifiers).
- **Wayland / `fcitx5` / Chromium input:** `wtype` silently drops `-` and `.` in Brave/Chromium under `fcitx5`. Keep ASCII typing on `ydotool type --file -` (kernel `uinput`, requires `ydotool.service` / `/run/user/$UID/.ydotool_socket`), single/navigation/Tab/Return keys on `ydotool key` evdev keycodes, and `wtype` only as fallback for non-ASCII. Run `wl-copy` with `stdout=DEVNULL, stderr=DEVNULL` so its clipboard daemon fork never hangs `subprocess.run`.
- **FastMCP dual-return tools (`output_schema=None`):** Every `@mcp.tool` returning `str | list[Any]` (e.g., `[FastMCPImage, json_str]` or `"ABORTED_BY_USER"`) must decorate with `@mcp.tool(output_schema=None)` so Pydantic output-schema serialization does not fail on `FastMCPImage`. Cover every dual-return tool in `mcp/test_server.py` through `fastmcp.Client(server.mcp).call_tool(...)`.
- **Wayland wire client (`_WaylandWireClient`):** Queries `ext_foreign_toplevel_list_v1` and `hyprland_toplevel_mapping_manager_v1` to map Hyprland window addresses to `grim -T` identifiers. Client object IDs must allocate strictly sequentially starting at `2` (no gaps), `window_address(high, low)` reconstructs as `f"0x{(high << 32) | low:x}"`, and the socket read buffer must persist across `wl_display.sync` round-trips.
- **Kill-switch & fail-closed session-lock safety:** Check `_check_suspended()` (manual `${XDG_RUNTIME_DIR:-/tmp}/agent-control/stop` lockfile + Hyprland `solitaryBlockedBy` and `loginctl` lock verification) before every input/capture action and across loops/waits (`_interruptible_sleep`), returning `ABORTED_BY_USER`, `SESSION_LOCKED`, or `SESSION_LOCK_UNVERIFIABLE` (fail closed whenever locked or unverifiable, including mid-operation). Wrap held-button operations (such as `drag`) in `try/finally` so button-up always fires on abort/suspension.
- **Hyprland single-seat boundary:** Hyprland exposes one `wl_seat` (one shared cursor, focus, and clipboard). Background *capture/OCR* of inactive workspaces works via `grim -T` (reflects the last rendered frame; silently spawned windows may need one visit first); concurrent background OS input without hijacking user focus is unsupported inside a single Hyprland session.

## Versioning, Git, and Completion Criteria
- **SemVer (`SERVER_VERSION` in `mcp/server.py`):** Keep `SERVER_VERSION`, `manifest.json`, `antigravity/plugin.json`, `packaging/PKGBUILD`, and `skills/hyprland-desktop/SKILL.md` in sync. Bump patch for bugfixes, minor for backwards-compatible additive tools/parameters, major only for breaking API changes.
- **Git discipline:** Create focused git commits in this repo for every logical change and annotated tags (`git tag -a vX.Y.Z -m "..."`) on version bumps. Keep `.venv/` and `__pycache__/` untracked.
- **Done checklist for changes:**
  1. Every test in `mcp/test_server.py` passes, including new coverage for added/changed behavior and `fastmcp.Client` serialization for dual-return tools.
  2. `omarchy plugin validate .` passes with exit code 0 (zero symlinks).
  3. Read-only live smoke check confirms expected metadata (`server.version`, `stale: False`) with zero desktop input.
  4. If tool signatures or `SERVER_VERSION` changed, update `skills/hyprland-desktop/SKILL.md` and manifests, and verify signature parity against `mcp/server.py`.
  5. Commit changes (and tag if version bumped), then remind the user to reload `hyprland-desktop` in Antigravity.
