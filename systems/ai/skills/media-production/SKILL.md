---
name: media-production
description: Render Vega-Lite charts, Mermaid diagrams, PNG tables (visuals MCP), or probe/process audio and video (ffmpeg MCP).
---
# Media Production (`mcp_media`)

Use `mcp_media` for rendered charts, diagrams, tables, and audio/video processing. Output files attach to Discord automatically.

## Visuals (`server: "visuals"`)
- **Charts (`tool: "renderChart"`)**: Pass `arguments: {"spec": {...}}` with a complete Vega-Lite v5 JSON object:
  - Always include `"$schema": "https://vega.github.io/schema/vega-lite/v5.json"`, `"data": {"values": [...]}`, `"mark"`, and `"encoding"`.
  - Set explicit `"width"` (e.g. `600`) and `"height"` (e.g. `360`) so labels do not clip.
- **Diagrams (`tool: "renderDiagram"`)**: Pass `arguments: {"source": "<mermaid code>"}`.
  - Quote node labels containing parentheses, brackets, or colons: `A["API Gateway (v2)"]` instead of `A[API Gateway (v2)]`.
  - Prefer `flowchart TD` / `flowchart LR`, `sequenceDiagram`, `stateDiagram-v2`, `classDiagram`, or `erDiagram`.
- **Tables (`tool: "renderTable"`)**: Pass `arguments: {"title": "...", "headers": [...], "rows": [[...], ...]}`.
  - Keep cell values concise; prefer `renderTable` over wide ASCII tables that wrap poorly on mobile Discord.

## FFmpeg (`server: "ffmpeg"`)
- **Inspect first (`tool: "probeMedia"`)**: Pass `arguments: {"source": "https://..."}` to check duration, codecs, and streams before editing.
- **Transform (`tool: "runFfmpeg"`)**: Pass `arguments: {"sources": ["https://..."], "args": [...], "outputExtension": "mp4"}`.
  - Only public `https://` URLs are supported. Keep outputs under Discord's 10 MB attachment limit (e.g. downscale or cap bitrate for video).
- If unsure of exact parameter names on either server, call `mcp_media` with `action: "list"` once first.
