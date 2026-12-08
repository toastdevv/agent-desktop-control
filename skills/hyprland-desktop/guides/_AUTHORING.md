# Guide Authoring Rules (`~/.config/agent-desktop-control/guides/`)

Write a guide when an application, website, or workflow has recurring UI bottlenecks (math editors, canvas widgets, non-obvious shortcuts, async rendering delays, or multi-step forms) that future sessions can solve faster.

## Where Guides Live & How They Are Indexed

Personal guides are stored outside the skill directory at `~/.config/agent-desktop-control/guides/` (or `$AGENT_CONTROL_GUIDES_DIR` if set) so updating `SKILL.md` never overwrites them and every harness shares the same playbooks:

1. Name files by lowercase slug: `~/.config/agent-desktop-control/guides/<slug>.md` (examples: `overleaf.md`, `obsidian.md`, `web-homework-platform.md`).
2. **Update `~/.config/agent-desktop-control/guides/INDEX.md` in the same edit** whenever you add, rename, or delete a guide — **never edit `SKILL.md`**. Keep each row to one scannable line:

   ```markdown
   # Context Guides Index

   | Guide | Match (app / domain / window) | Covers |
   |---|---|---|
   | [`<slug>.md`](<slug>.md) | `<window class / domain / app name>` | <1-line summary of recipes & gotchas> |
   ```

## Hard Rules

- **Length cap:** Keep each guide between **40 and 110 lines**. Split by distinct sub-workflow only if one guide exceeds 110 lines.
- **No session-specific or private data:** Store reusable patterns only. Never record assignment answers, account emails, passwords, tokens, grades, or personal document/problem URLs.
- **Recipes over brittle pixels:** Hardcoded `(x, y)` coordinates break across monitors (`eDP-1` vs `HDMI-A-1`), window splits, zoom levels, and dynamic banners. Prefer, in order:
  1. Native keyboard shortcuts (`press_key`, `hotkey`) and `paste_text`.
  2. OCR anchors (`find_text` or `run_actions` `{"action": "click_text", ...}`) scoped to a pane `region`.
  3. Reusable `run_actions` macro patterns with placeholders (e.g. `<numerator>`, `<answer>`).
  4. Relative pane ratios or `screenshot(grid=True, region=...)` only when no shortcut or OCR anchor exists.
- **No duplication:** Never repeat general MCP mechanics already in `SKILL.md` (coordinate math, kill-switch rules, `ydotool` details). Document only what is specific to this app/site.
- **Update in place, prune sediment:** When an existing guide has stale steps or newly discovered shortcuts, edit or delete the outdated lines directly rather than appending contradictory notes at the bottom.

## Guide Template

```markdown
# <App or Site Name>

- **Match:** `<window class, title pattern, or URL domain>`
- **Verified:** `<YYYY-MM-DD>` (`eDP-1` / `HDMI-A-1`)
- **Assumptions:** `<window state, zoom, or active mode if relevant>`

## Fast Interaction Recipes

- **<Common task 1>:** Prefer `<hotkey / run_actions sequence>`.
- **<Common task 2>:** Example `run_actions` macro:
  ```json
  [
    {"action": "click_text", "query": "<anchor>", "region": ["<x>", "<y>", "<w>", "<h>"], "fast": true},
    {"action": "type", "text": "<value>", "fast": true},
    {"action": "key", "key": "Right"}
  ]
  ```

## Anchors & Layout

- **OCR anchors (`find_text` / `click_text`):** List reliable button/tab labels and any duplicate-label `occurrence` tips.
- **Crop `region` hints:** Describe which pane to crop (e.g. right problem/editor pane) and how to recognize it visually.
- **Dynamic layout shifts:** Note which actions shift elements below them (feedback banners, expanded accordions, inline drawers).

## Gotchas & Timing

- **Input quirks:** Note special editors (rich text, math boxes, canvas) and whether `type`, `paste`, or toolbar buttons work best.
- **Async delays:** Recommended `wait_for(...)` queries or `after_ms` / `screenshot_after_ms` values after submits or transitions, and how to confirm completion without double-submitting.
```
