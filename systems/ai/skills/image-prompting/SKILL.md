---
name: image-prompting
description: Choose the right image model (MOSS Image, FLUX, Klein, Nano Banana) and craft high-accuracy generation or edit prompts.
---
# Image Generation & Editing (`generate_media`)

## Model Selection
- **Default (`moss-image`)**: Best general-purpose default; strong native-resolution detail and accurate on-image text rendering.
- **Fast sketches (`flux`, `zimage`)**: Low-latency alternatives when speed matters over typography.
- **Editing / Reference images (`nano-banana-2.1` or `nano-banana-2-lite`)**: Use whenever `image_url` is provided (user attachment or replied-to image) or when the user requests a specific `aspect_ratio` (`1:1`, `16:9`, `9:16`, `4:3`, `3:4`, `4:5`, `5:4`, `3:2`, `2:3`, `21:9`).

## Prompting Rules
1. Write a concrete narrative scene (subject, action, setting, framing, lighting, medium) instead of comma-separated keyword spam.
2. Frame positively: describe what should appear, not what to avoid.
3. Quote exact on-image text verbatim (e.g. `a neon sign reading "OPEN 24/7"`) and specify exact HEX colors (`#1E293B`) when color precision matters.
4. **For edits (`image_url` set)**: Target one specific change clearly and end with an explicit keep clause locking untouched regions (e.g. `Keep the subject's face, pose, lighting, and background unchanged.`).
5. Never invent an `image_url`; only pass a URL present in the current turn or reply context.
