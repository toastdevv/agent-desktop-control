---
name: hyprland-desktop
description: >-
  Operational runbook for controlling the Omarchy Quattro (Hyprland/Wayland)
  desktop using the hyprland-desktop MCP server (v2.0.0). Use when switching
  workspaces, inspecting or focusing windows, capturing screenshots, locating text
  with OCR, running desktop action macros, dragging, or typing/pasting into
  Wayland, terminal, or Chromium/Brave apps.
---

# Hyprland Desktop Automation (Omarchy Quattro)

Use the `hyprland-desktop` MCP tools directly (registered as `hyprland-desktop`, or prefixed if installed via the `agent-desktop-control` Antigravity plugin)—do not shell out to `hyprctl` unless diagnosing a broken server.

## 0. Context Guides (Check First)

Personal app/site guides live outside the installed skill directory at `~/.config/agent-desktop-control/guides/` (overridable via `$AGENT_CONTROL_GUIDES_DIR`) so updating `SKILL.md` never overwrites your guides:

- **Before starting multi-step work in an app or website:** Read `~/.config/agent-desktop-control/guides/INDEX.md` (if present) or list `~/.config/agent-desktop-control/guides/` to find a matching `<slug>.md`.
- **Creating or updating a guide:** Read and follow [`guides/_AUTHORING.md`](guides/_AUTHORING.md), write to `~/.config/agent-desktop-control/guides/<slug>.md`, and update `~/.config/agent-desktop-control/guides/INDEX.md` — **never edit `SKILL.md`**.

## 1. Inspecting State, Windows, and Switching Workspaces
- **Check state & staleness first:** Call `get_desktop_state` to inspect active window, cursor position, monitor layout, and `server.stale`. If `server.stale` is `true`, ask the user to reload `hyprland-desktop` in MCP Servers before relying on new tool schemas.
- **List & focus windows:** Use `list_windows` (sorted by `focusHistoryID`) and `focus_window(address=..., window_class=..., title=...)`.
- **Switch workspace:** Use `switch_workspace(workspace, monitor=None)`. Omarchy Quattro assigns per-monitor workspace blocks (e.g. `eDP-1` uses `1`–`10`, external monitors use `51`–`60`+), so check `get_desktop_state` / `monitors` if unsure which monitor owns a workspace.

## 2. Batching, OCR, Disk Output, and Lean Screenshots
- **Batch multi-step interactions with `run_actions`:** Combine sequences of `click`, `click_text`, `drag`, `type`, `paste`, `key`, `hotkey`, `scroll`, `sleep`, `wait_for`, `screenshot`, `switch_workspace`, and `focus_window` into one MCP turn, with optional `default_cadence="minimal"`, `restore_workspace=True` (snapshots and restores your starting workspace/monitor after capturing any post-action screenshot), and `screenshot_after_ms` / `screenshot_save_path` / `screenshot_preset="lean"` at the end.
- **Paginate & capture multi-page UIs in one turn:** Use `paginate_and_capture` for key- or click-driven flows (web slide decks, PDF viewers, carousels, e-readers). Provide one trigger (`key`, `click`, or `click_text`), let it poll locally via `wait_mode="change_then_stable"`, and pass `save_dir` (defaulting to `return_images=False`) to stream zero-padded frames directly to disk without inflating context.
- **Read short text without vision tokens (`read_text`):** Use `read_text(region=..., window=..., workspace=..., preprocess="auto")` to read counters, headers, or status bars as plain JSON (`text`, `lines`, `preprocess_used`) with zero image payload.
- **Locate targets with dark-mode & fuzzy OCR:** Use `find_text(query, monitor=..., region=..., window=..., workspace=..., near=[x, y], below_text=..., above_text=...)` or `run_actions` `{"action": "click_text", "query": "...", ...}` (powered by `tesseract`) to get exact global `(x, y)` coordinates, `target_size`, `contrast`, and `likely_disabled` hints as plain JSON. `preprocess="auto"` automatically inverts dark-mode captures and 2×-upscales small crops (rescaling coordinates back cleanly), `normalize_separators=True` treats `_`, `-`, `.`, and spaces equivalently for `snake_case`/punctuated filenames, and `match_mode="fuzzy"` handles minor single-character OCR noise.
- **Read inactive workspaces or background windows without switching:** Pass `workspace="1"` or `window="draw.io"` (address/class/title substring) to `screenshot`, `read_text`, `find_text`, or `wait_for` to inspect via `grim -T` without changing focus or disrupting the user. Inactive windows show their last rendered frame, and silently spawned windows may need one workspace visit before first render.
- **Save captures directly to disk when images aren't needed inline:** Pass `save_path` on `screenshot` / `wait_for(screenshot_save_path=...)` / `run_actions(screenshot_save_path=..., or {"action": "screenshot", "save_path": ...})`, or `save_dir` on `scroll_and_capture` / `paginate_and_capture`. All disk destinations are strictly confined to `$AGENT_CONTROL_CAPTURE_DIR` (defaults to `${XDG_CACHE_HOME:-$HOME/.cache}/agent-desktop-control/captures`; relative paths resolve inside it, while paths outside or traversing symlinks are rejected). Existing files are preserved by default (never overwritten unless the user explicitly sets `AGENT_CONTROL_ALLOW_OVERWRITE=1`). Inline image attachments are omitted by default when saving to disk unless `return_image=True` / `return_images=True` / `return_screenshot=True` is explicitly requested.
- **Keep screenshots lean:**
  - Use `preset="lean"` (`max_width<=1024`, `image_format="webp"`, `quality<=72`) for routine checks to minimize payload size and avoid file offloading; check `file_size_bytes` in metadata to tune further. Other presets: `"detail"` (`max_width=1600`, `jpeg`, `quality>=88`) and `"lossless"` (raw `png`).
  - Without a preset, `screenshot` defaults to `image_format="jpeg"` (`quality=82`) whenever `max_width > 0`, and `"png"` when `max_width <= 0` (or infers from `save_path` suffix when omitted).
  - Pass `region=[x, y, width, height]` to capture only the active pane/dialog.
  - Pass `grid=True` (`grid_step=100`) to overlay labeled 100px global `(x, y)` lines plus unlabeled 50px sub-grid lines (`grid_substep=50`) for sharper coordinate estimation (compact typography/spacing activates automatically on small crops).
  - In long visual sessions, recommend `/compact` every few items to keep turn latency low.
- **Map coordinates:** For uncropped/scaled screenshots, convert pixels via:
  `global_x = round(origin_x + image_x * scale_x)` and `global_y = round(origin_y + image_y * scale_y)`.

## 3. Clicking, Dragging, Scrolling, Typing, Pasting, and Keys
- **Click precision & cadence:** `move_and_click`, `click_and_type`, `paginate_and_capture`, and `run_actions` always click the exact target `(x, y)` coordinates with zero random offset. Use `fast=True` (`cadence="fast"`) for routine actions or `cadence="minimal"` (`default_cadence="minimal"` in `run_actions`) for multi-click bursts.
- **Targeted & multi-frame scrolling & pagination:** Pass `x, y` to `scroll(direction, amount, x=..., y=..., cadence="minimal")` to hover over a scrollable pane without clicking and scroll in one deterministic burst. Use `scroll_and_capture(...)` (`steps` `1..25`, or `1..50` when `save_dir` is set with `return_images=False`; optional `stitch=True`, `stop_when_unchanged=True`, `return_to_start=True`) to inspect tall panes, and `paginate_and_capture(...)` (`max_steps` `1..200`) for key- or click-paginated UIs.
- **Dragging:** Use `drag(start_x, start_y, end_x, end_y, ...)` (or `{"action": "drag", ...}` in `run_actions`) for sliders, selection boxes, or drag-and-drop; button release is guaranteed on kill-switch abort.
- **Post-action verification in one turn:** Pass `screenshot_after_ms` (plus optional `screenshot_region`, `screenshot_grid=True`, `screenshot_preset="lean"`) on `move_and_click`, `drag`, `click_and_type`, `scroll`, or `run_actions`—or place a `{"action": "wait_for", ...}` step inside `run_actions`—to avoid extra screenshot round-trips.
- **Batch form entry:** Prefer `click_and_type(x, y, text, clear_existing=..., submit=..., use_paste=..., fast=..., screenshot_after_ms=...)` for single-field inputs.
- **Typing & pasting:** `type_text` uses `ydotool type --file -` (kernel uinput) for ASCII and `ydotool key` for Tab/Return, handling `-`, `.`, and punctuation reliably under `fcitx5` and Brave/Chromium. Use `paste_text(text, restore_clipboard=False)` for long/multiline/Unicode strings (auto `Ctrl+Shift+V` in terminals, `Ctrl+V` elsewhere).
- **Single keys & chords:** Use `press_key(key, modifiers="", repeat=1)` for navigation/editing/symbol keys (`Home`, `End`, `BackSpace`, `Delete`, `Return`, `Tab`, `Escape`, `minus`, `KP_Subtract`, `period`, `Up`/`Down`/`Left`/`Right`, `F1`–`F12`), and `hotkey(modifiers, key, window="activewindow")` for chords.
- **Layout shifts:** Use `click_text` (with `region`, `below_text`, `above_text`, or `near`) or re-capture after any UI mutation that shifts elements below it.

## 4. Handling Web App Latency
- Prefer `wait_for` (standalone or as a `run_actions` step) over conservative fixed `after_ms` sleeps:
  - `wait_for(any_of=["Correct", "Incorrect"], timeout_ms=4000, poll_ms=200, return_screenshot=True)` returns as soon as OCR sees the result (skipping duplicate OCR when frames haven't changed, and applying dark-mode/upscale preprocessing when `preprocess="auto"`).
  - `wait_for(mode="change_then_stable", timeout_ms=4000, stable_ms=400, screenshot_save_path=...)` or `mode="stable"` waits for page transitions/renders to finish settling before saving or capturing.
  - All `wait_for` and `paginate_and_capture` polls check `${XDG_RUNTIME_DIR:-/tmp}/agent-control/stop` (or `$AGENT_CONTROL_RUNTIME_DIR/stop`) and session lock state, aborting cleanly on `ABORTED_BY_USER` or `SESSION_LOCKED`.
- If a screenshot shows a Submit button with a focus outline and no feedback/error banner yet, use `wait_for` before clicking Submit again to avoid double-submission.

## 5. Kill-Switch & Session-Lock Compliance
- Stop immediately without sending further input or captures if any `hyprland-desktop` tool returns `ABORTED_BY_USER`, `SESSION_LOCKED`, or `SESSION_LOCK_UNVERIFIABLE`, or if `get_desktop_state` reports `agent_stopped: true` or `session_lock.state != "unlocked"`.
- Desktop input and screen/window capture fail closed whenever the Hyprland session is locked or its lock state cannot be verified (including operations already in progress).
- The user can halt control anytime via `SUPER + Y` (`scripts/stop_agent.sh`) or the `toastdevv.agent-desktop-control` Omarchy bar widget, and re-arm via `SUPER + ALT + Y` (`scripts/reset_agent.sh`).

## 6. Tool Signatures (v2.0.0)
These signatures match the live `hyprland-desktop` v2.0.0 schemas—call tools directly via `call_mcp_tool` without reading `<tool>.json` first unless `server.stale` is `true` or a call fails with an argument/schema error.

```python
get_desktop_state()
list_windows()
switch_workspace(workspace: str, monitor: str | None = None)
focus_window(address: str | None = None, window_class: str | None = None, title: str | None = None)
screenshot(max_width: int = 1280, monitor: str | None = None, after_ms: int = 0, region: list[int] | None = None, image_format: str | None = None, quality: int = 82, grid: bool = False, grid_step: int = 100, window: str | None = None, workspace: str | None = None, preset: str | None = None, save_path: str | None = None, return_image: bool | None = None)
read_text(region: list[int] | None = None, monitor: str | None = None, window: str | None = None, workspace: str | None = None, min_confidence: float = 30.0, preprocess: str = "auto")
find_text(query: str, monitor: str | None = None, region: list[int] | None = None, case_sensitive: bool = False, match_mode: str = "contains", min_confidence: float = 30.0, window: str | None = None, workspace: str | None = None, near: list[int] | None = None, below_text: str | None = None, above_text: str | None = None, preprocess: str = "auto", normalize_separators: bool = True)
wait_for(mode: str = "auto", text: str | None = None, any_of: list[str] | None = None, gone: bool = False, timeout_ms: int = 4000, poll_ms: int = 200, stable_ms: int = 400, change_threshold: float = 0.002, monitor: str | None = None, region: list[int] | None = None, window: str | None = None, workspace: str | None = None, case_sensitive: bool = False, match_mode: str = "contains", min_confidence: float = 30.0, return_screenshot: bool = False, screenshot_max_width: int = 1280, screenshot_format: str | None = None, screenshot_quality: int = 82, screenshot_grid: bool = False, screenshot_grid_step: int = 100, screenshot_preset: str | None = None, preprocess: str = "auto", normalize_separators: bool = True, screenshot_save_path: str | None = None)
move_and_click(x: int, y: int, button: str = "left", double_click: bool = False, fast: bool = False, cadence: str | None = None, screenshot_after_ms: int | None = None, screenshot_region: list[int] | None = None, screenshot_max_width: int = 1280, screenshot_grid: bool = False)
drag(start_x: int, start_y: int, end_x: int, end_y: int, button: str = "left", fast: bool = False, cadence: str | None = None, hold_ms: int = 60, screenshot_after_ms: int | None = None, screenshot_region: list[int] | None = None, screenshot_max_width: int = 1280, screenshot_grid: bool = False)
click_and_type(x: int, y: int, text: str, button: str = "left", double_click: bool = False, clear_existing: bool = False, submit: bool = False, use_paste: bool = False, fast: bool = False, cadence: str | None = None, screenshot_after_ms: int | None = None, screenshot_region: list[int] | None = None, screenshot_max_width: int = 1280, screenshot_grid: bool = False)
type_text(text: str, fast: bool = False, cadence: str | None = None)
paste_text(text: str, restore_clipboard: bool = False)
press_key(key: str, modifiers: str = "", repeat: int = 1)
hotkey(modifiers: str, key: str, window: str = "activewindow")
scroll(direction: str, amount: int, x: int | None = None, y: int | None = None, fast: bool = False, cadence: str | None = None, screenshot_after_ms: int | None = None, screenshot_region: list[int] | None = None, screenshot_max_width: int = 1280, screenshot_grid: bool = False)
scroll_and_capture(direction: str = "down", amount: int = 5, steps: int = 3, x: int | None = None, y: int | None = None, settle_ms: int = 250, include_initial: bool = True, stop_when_unchanged: bool = True, change_threshold: float = 0.002, return_to_start: bool = False, stitch: bool = False, cadence: str = "minimal", monitor: str | None = None, region: list[int] | None = None, max_width: int = 1024, image_format: str | None = None, quality: int = 75, grid: bool = False, grid_step: int = 100, preset: str | None = None, save_dir: str | None = None, filename_prefix: str = "frame_", return_images: bool | None = None)
paginate_and_capture(key: str | None = None, modifiers: str = "", click: list[int] | None = None, click_text: str | None = None, click_region: list[int] | None = None, max_steps: int = 30, include_initial: bool = True, wait_mode: str = "change_then_stable", timeout_ms: int = 6000, poll_ms: int = 200, stable_ms: int = 400, change_threshold: float = 0.002, settle_ms: int = 250, stop_when_unchanged: bool = True, consecutive_unchanged_to_stop: int = 1, cadence: str = "minimal", monitor: str | None = None, region: list[int] | None = None, max_width: int = 1280, image_format: str | None = None, quality: int = 82, preset: str | None = None, grid: bool = False, grid_step: int = 100, save_dir: str | None = None, filename_prefix: str = "frame_", return_images: bool | None = None)
run_actions(steps: list[dict], default_cadence: str | None = None, screenshot_after_ms: int | None = None, screenshot_monitor: str | None = None, screenshot_region: list[int] | None = None, screenshot_max_width: int = 1280, screenshot_format: str | None = None, screenshot_quality: int = 82, screenshot_grid: bool = False, screenshot_grid_step: int = 100, screenshot_preset: str | None = None, restore_workspace: bool = False, screenshot_save_path: str | None = None, return_screenshot: bool | None = None)
```

`run_actions` step dicts (keyed by `"action"`):
- `click`: `x, y` (+ optional `button, double_click, fast, cadence`)
- `click_text`: `query` (+ optional `region, monitor, near, below_text, above_text, occurrence, match_mode, case_sensitive, preprocess, normalize_separators, button, double_click, fast, cadence`)
- `drag`: `start_x, start_y, end_x, end_y` (+ optional `button, fast, cadence, hold_ms`)
- `type`: `text` (+ optional `fast, cadence`) | `paste`: `text` (+ optional `restore_clipboard`)
- `key`: `key` (+ optional `modifiers, repeat`) | `hotkey`: `modifiers, key` (+ optional `window`)
- `scroll`: `direction, amount` (+ optional `x, y, fast, cadence`) | `sleep`: `ms`
- `wait_for`: optional `mode, text, any_of, gone, timeout_ms, poll_ms, stable_ms, change_threshold, region, monitor, window, workspace, case_sensitive, match_mode, min_confidence, preprocess, normalize_separators, screenshot_save_path, fail_on_timeout`
- `screenshot`: optional `region, monitor, window, workspace, after_ms, max_width, image_format, quality, preset, grid, grid_step, save_path, return_image`
- `switch_workspace`: `workspace` (+ optional `monitor`) | `focus_window`: `address / window_class / title`
