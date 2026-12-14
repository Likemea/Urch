---
name: generative-ui
description: Build interactive Discord embeds with clickable buttons, dropdowns, state variables, quizzes, flashcards, polls, or mini-games using render_ui.
---
# Generative Discord UI (`render_ui`)

Use `render_ui` whenever the user asks for clickable buttons, dropdowns, interactive embeds, polls, quizzes, flashcards, counters, tabbed guides, or simple text mini-games. Do NOT call `render_ui` for normal chat replies.

## Core Concepts
- **Single screen**: pass `embed` + `components` (plus optional `state`).
- **Multi-screen (quizzes, flashcards, guides, CYOA)**: pass `pages` (each page is an embed with `id`, `title`, `description`, `color`, `fields`, and optional page-local `components`). Top-level `components` appear on every page.
- **Live state**: define `state: {"score": 0, ...}` and reference `{score}`, `{page}`, `{total_pages}` inside any `title`, `description`, `footer`, `field.value`, button `label`, or `reply` text.
- **Illustrated embeds & chart dashboards**: `image` and `thumbnail` accept `https://...` URLs or `attachment://<filename>` for image files generated earlier in the same turn (from `generate_media`, `execute_code`, or `mcp_media` — each tool reports its exact `attachment://...` filename). Each page in `pages` can reference its own attached chart or scene image.
- **Colors**: `blurple`, `blue`, `green`, `red`, `gold`, `orange`, `purple`, `pink`, `teal`, `dark`, or `#RRGGBB`.
- **Button styles**: `primary` (blurple), `secondary` (gray), `success` (green), `danger` (red), `link` (requires `url`).
- **Auto-layout**: rows pack automatically (5 buttons or 1 select per row, max 5 rows). Keep labels short and crisp.
- **After calling `render_ui`**: keep your final text reply very brief (1 short line or empty) — do not repeat the embed contents in plain text.

## Actions Reference
- `goto`: switch page (`target`: `"next"`, `"prev"`, page `id`, or 0-based index).
- `reply`: show an ephemeral (default) or public message (`text`, optional `ephemeral: false`).
- `increment`: add `delta` to `state[key]` (optional `min`, `max`, `goto`, `reply`).
- `set_state`: update `state` keys via `updates: {...}` (optional `goto`, `reply`).
- `toggle`: flip `state[key]` between `on_value` / `off_value` (optional `on_label` / `off_label`).
- `vote`: live channel poll button (`option`, optional `allow_multiple: false`). Sets `public: true` automatically and renders a live vote bar.
- `quiz`: trivia answer button (`correct: true|false`, `feedback`, optional `points: 1`, `next_page`). Tracks `{score}` and `{answered}` once per page. Use uniform `secondary` style for all choices (the engine also shuffles quiz buttons automatically).
- `link`: external URL button (`url`: `https://...`).
- `modal`: open a Discord form (`modal_title`, `inputs: [{key, label, placeholder?, default?, style?: "short"|"paragraph", required?, max_length?}]`, 1–5 inputs). Submitted values save into `state[key]` and can optionally chain `goto`, `reply`, or `prompt` (owner-only `ask_urch` callback with the new state).
- `ask_urch`: send a follow-up prompt + current UI state back into Urch's conversation context (`prompt`, optional `include_state: true`, optional `in_place: true`). Owner-only. If Urch calls `render_ui` on the next turn, the message swaps in-place seamlessly.
- `select` (`type: "select"`): dropdown with `placeholder` and `options: [{label, value, description?, action?, goto?, reply?, set_state?, increment?, correct?, feedback?, prompt?, include_state?, in_place?}]`.

## Recipes

### 1. Click Counter / Interactive Button
```json
{
  "embed": {"title": "Button Press", "description": "Clicks: **{clicks}**", "color": "blurple"},
  "state": {"clicks": 0},
  "components": [
    {"label": "Click me", "style": "primary", "action": "increment", "key": "clicks", "delta": 1},
    {"label": "Reset", "style": "secondary", "action": "set_state", "updates": {"clicks": 0}}
  ]
}
```

### 2. Multi-Question Quiz
```json
{
  "state": {"score": 0},
  "pages": [
    {
      "id": "q1",
      "title": "Q1: Python",
      "description": "Which keyword defines an async coroutine?\nScore: **{score}**",
      "color": "teal",
      "components": [
        {"label": "defer", "style": "secondary", "action": "quiz", "correct": false, "feedback": "Nope, that's Go.", "next_page": "q2"},
        {"label": "async def", "style": "secondary", "action": "quiz", "correct": true, "feedback": "Right! `async def` defines a coroutine.", "next_page": "q2"}
      ]
    },
    {
      "id": "q2",
      "title": "Results",
      "description": "Final score: **{score}/1**",
      "color": "gold"
    }
  ]
}
```

### 3. Live Channel Poll
```json
{
  "embed": {"title": "Next Game Night?", "description": "Vote for tonight's game.", "color": "green"},
  "public": true,
  "components": [
    {"label": "Minecraft", "style": "primary", "action": "vote", "option": "Minecraft"},
    {"label": "Terraria", "style": "success", "action": "vote", "option": "Terraria"}
  ]
}
```

### 4. AI-Driven Adventure / Adaptive Step (`ask_urch`)
```json
{
  "embed": {"title": "The Iron Door", "description": "HP: **{hp}** • Gold: **{gold}**\nA rusty door hums ahead.", "color": "purple"},
  "state": {"hp": 10, "gold": 3},
  "components": [
    {"label": "Open the door", "style": "primary", "action": "ask_urch", "prompt": "I open the rusty door. Narrate what happens and render the next scene with updated HP/gold."},
    {"label": "Drink potion (+3 HP)", "style": "success", "action": "increment", "key": "hp", "delta": 3, "max": 10}
  ]
}
```

### 5. Text Input Form (`modal` → state or `ask_urch`)
```json
{
  "embed": {"title": "Word Guess", "description": "Last guess: **{guess}**", "color": "blue"},
  "state": {"guess": "—"},
  "components": [
    {
      "label": "Enter Guess",
      "style": "primary",
      "action": "modal",
      "modal_title": "Submit Your Guess",
      "inputs": [{"key": "guess", "label": "5-letter word", "placeholder": "CRANE", "max_length": 5}],
      "prompt": "Check my guess '{guess}' against the secret word and render the updated board."
    }
  ]
}
```
