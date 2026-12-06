---
name: hyprland-desktop
description: >-
  Operational runbook for controlling the Omarchy Quattro (Hyprland/Wayland)
  desktop using the hyprland-desktop MCP server (v1.6.0). Use when switching
  workspaces, inspecting or focusing windows, capturing screenshots, locating text
  with OCR, running desktop action macros, dragging, or typing/pasting into
  Wayland, terminal, or Chromium/Brave apps.
---

# Hyprland Desktop Automation (Omarchy Quattro)

Use the `hyprland-desktop` MCP tools directly (registered as `hyprland-desktop`, or prefixed if installed via the `agent-desktop-control` Antigravity plugin)—do not shell out to `hyprctl` unless diagnosing a broken server.

## 0. Context Guides (Check First)

Before starting multi-step work in an app or website, scan `guides/` (ignoring `_AUTHORING.md`) for any locally added app/site guides and match against the table below if populated:

| Guide | Match (app / domain / window) | Covers |
|---|---|---|
| *(none bundled by default)* | *(add local guides under `guides/<slug>.md`)* | *App-specific shortcuts, OCR anchors, and timing gotchas* |

- **Creating or updating a guide:** Read and follow [`guides/_AUTHORING.md`](guides/_AUTHORING.md), and keep the table above in sync.

## 1. Inspecting State, Windows, and Switching Workspaces
- **Check state & staleness first:** Call `get_desktop_state` to inspect active window, cursor position, monitor layout, and `server.stale`. If `server.stale` is `true`, ask the user to reload `hyprland-desktop` in MCP Servers before relying on new tool schemas.
- **List & focus windows:** Use `list_windows` (sorted by `focusHistoryID`) and `focus_window(address=..., window_class=..., title=...)`.
- **Switch workspace:** Use `switch_workspace(workspace, monitor=None)`. Omarchy Quattro assigns per-monitor workspace blocks (e.g. `eDP-1` uses `1`–`10`, external monitors use `51`–`60`+), so check `get_desktop_state` / `monitors` if unsure which monitor owns a workspace.

## 2. Batching, OCR, and Lean Screenshots
- **Batch multi-step interactions with `run_actions`:** Combine sequences of `click`, `click_text`, `drag`, `type`, `paste`, `key`, `hotkey`, `scroll`, `sleep`, `switch_workspace`, and `focus_window` into one MCP turn, with optional `default_cadence="minimal"` and `screenshot_after_ms` at the end.
- **Locate buttons without pixel math:** Use `find_text(query, monitor=..., region=..., window=..., workspace=...)` or `run_actions` `{"action": "click_text", "query": "..."}` (powered by `tesseract`) to get exact global `(x, y)` coordinates and `target_size` as plain JSON.
- **Read inactive workspaces or background windows without switching:** Pass `workspace="1"` or `window="draw.io"` (address/class/title substring) to `screenshot` or `find_text` to capture via `grim -T` without changing focus or disrupting the user. Inactive windows show their last rendered frame, and silently spawned windows may need one workspace visit before first render.
- **Keep screenshots lean:**
  - `screenshot` defaults to `image_format="jpeg"` (`quality=82`) whenever `max_width > 0`, and `"png"` when `max_width <= 0` (pass `image_format="png"` explicitly for lossless capture).
  - Pass `region=[x, y, width, height]` to capture only the active pane/dialog, and `max_width=1024`–`1280` for routine visual checks.
  - Pass `grid=True` (`grid_step=100`) when you need to read exact global `(x, y)` coordinates directly from the image without running a script.
  - In long visual sessions, recommend `/compact` every few items to keep turn latency low.
- **Map coordinates:** For uncropped/scaled screenshots, convert pixels via:
  `global_x = round(origin_x + image_x * scale_x)` and `global_y = round(origin_y + image_y * scale_y)`.

## 3. Clicking, Dragging, Typing, Pasting, and Keys
- **Click precision & cadence:** Pass `target_size` or `click_offset=false` on `move_and_click` / `click_and_type` for small or tight UI targets (auto mode only offsets inside browser windows when `target_size >= 28` px). Use `fast=True` (`cadence="fast"`) for routine actions or `cadence="minimal"` (`default_cadence="minimal"` in `run_actions`) for multi-click bursts.
- **Dragging:** Use `drag(start_x, start_y, end_x, end_y, ...)` (or `{"action": "drag", ...}` in `run_actions`) for sliders, selection boxes, or drag-and-drop; button release is guaranteed on kill-switch abort.
- **Post-action verification in one turn:** Pass `screenshot_after_ms` (plus optional `screenshot_region`, `screenshot_grid=True`) on `move_and_click`, `drag`, `click_and_type`, `scroll`, or `run_actions` to avoid an extra screenshot round-trip.
- **Batch form entry:** Prefer `click_and_type(x, y, text, clear_existing=..., submit=..., use_paste=..., fast=..., screenshot_after_ms=...)` for single-field inputs.
- **Typing & pasting:** `type_text` uses `ydotool type --file -` (kernel uinput) for ASCII and `ydotool key` for Tab/Return, handling `-`, `.`, and punctuation reliably under `fcitx5` and Brave/Chromium. Use `paste_text(text, restore_clipboard=False)` for long/multiline/Unicode strings (auto `Ctrl+Shift+V` in terminals, `Ctrl+V` elsewhere).
- **Single keys & chords:** Use `press_key(key, modifiers="", repeat=1)` for navigation/editing/symbol keys (`Home`, `End`, `BackSpace`, `Delete`, `Return`, `Tab`, `Escape`, `minus`, `KP_Subtract`, `period`, `Up`/`Down`/`Left`/`Right`, `F1`–`F12`), and `hotkey(modifiers, key, window="activewindow")` for chords.
- **Layout shifts:** Re-capture (or use `click_text`) after any UI mutation that shifts elements below it.

## 4. Handling Web App Latency
- Pass `after_ms` or `screenshot_after_ms` (e.g., `400`–`800` ms) after clicking Submit or triggering async transitions so the UI settles before capture (`screenshot(after_ms=...)` aborts cleanly on `${XDG_RUNTIME_DIR:-/tmp}/agent-control/stop` or `$AGENT_CONTROL_RUNTIME_DIR/stop`).
- If a screenshot shows a Submit button with a focus outline and no feedback/error banner yet, capture one more screenshot before clicking Submit again to avoid double-submission.

## 5. Kill-Switch Compliance
- Stop immediately without sending further input if any `hyprland-desktop` tool returns `ABORTED_BY_USER` or `get_desktop_state` reports `agent_stopped: true`.
- The user can halt control anytime via `SUPER + Y` (`scripts/stop_agent.sh`) or the `toastdevv.agent-desktop-control` Omarchy bar widget, and re-arm via `SUPER + ALT + Y` (`scripts/reset_agent.sh`).

## 6. Tool Signatures (v1.6.0)
These signatures match the live `hyprland-desktop` v1.6.0 schemas—call tools directly via `call_mcp_tool` without reading `<tool>.json` first unless `server.stale` is `true` or a call fails with an argument/schema error.

```python
get_desktop_state()
list_windows()
switch_workspace(workspace: str, monitor: str | None = None)
focus_window(address: str | None = None, window_class: str | None = None, title: str | None = None)
screenshot(max_width: int = 1280, monitor: str | None = None, after_ms: int = 0, region: list[int] | None = None, image_format: str | None = None, quality: int = 82, grid: bool = False, grid_step: int = 100, window: str | None = None, workspace: str | None = None)
find_text(query: str, monitor: str | None = None, region: list[int] | None = None, case_sensitive: bool = False, match_mode: str = "contains", min_confidence: float = 30.0, window: str | None = None, workspace: str | None = None)
move_and_click(x: int, y: int, button: str = "left", double_click: bool = False, click_offset: bool | None = None, target_size: int | None = None, fast: bool = False, cadence: str | None = None, screenshot_after_ms: int | None = None, screenshot_region: list[int] | None = None, screenshot_max_width: int = 1280, screenshot_grid: bool = False)
drag(start_x: int, start_y: int, end_x: int, end_y: int, button: str = "left", fast: bool = False, cadence: str | None = None, hold_ms: int = 60, screenshot_after_ms: int | None = None, screenshot_region: list[int] | None = None, screenshot_max_width: int = 1280, screenshot_grid: bool = False)
click_and_type(x: int, y: int, text: str, button: str = "left", double_click: bool = False, clear_existing: bool = False, submit: bool = False, use_paste: bool = False, click_offset: bool | None = None, target_size: int | None = None, fast: bool = False, cadence: str | None = None, screenshot_after_ms: int | None = None, screenshot_region: list[int] | None = None, screenshot_max_width: int = 1280, screenshot_grid: bool = False)
type_text(text: str, fast: bool = False, cadence: str | None = None)
paste_text(text: str, restore_clipboard: bool = False)
press_key(key: str, modifiers: str = "", repeat: int = 1)
hotkey(modifiers: str, key: str, window: str = "activewindow")
scroll(direction: str, amount: int, screenshot_after_ms: int | None = None, screenshot_region: list[int] | None = None, screenshot_max_width: int = 1280, screenshot_grid: bool = False)
run_actions(steps: list[dict], default_cadence: str | None = None, screenshot_after_ms: int | None = None, screenshot_monitor: str | None = None, screenshot_region: list[int] | None = None, screenshot_max_width: int = 1280, screenshot_format: str = "jpeg", screenshot_quality: int = 82, screenshot_grid: bool = False, screenshot_grid_step: int = 100)
```

`run_actions` step dicts (keyed by `"action"`):
- `click`: `x, y` (+ optional `button, double_click, click_offset, target_size, fast, cadence`)
- `click_text`: `query` (+ optional `region, monitor, occurrence, match_mode, case_sensitive, button, double_click, click_offset, target_size, fast, cadence`)
- `drag`: `start_x, start_y, end_x, end_y` (+ optional `button, fast, cadence, hold_ms`)
- `type`: `text` (+ optional `fast, cadence`) | `paste`: `text` (+ optional `restore_clipboard`)
- `key`: `key` (+ optional `modifiers, repeat`) | `hotkey`: `modifiers, key` (+ optional `window`)
- `scroll`: `direction, amount` | `sleep`: `ms`
- `switch_workspace`: `workspace` (+ optional `monitor`) | `focus_window`: `address / window_class / title`
