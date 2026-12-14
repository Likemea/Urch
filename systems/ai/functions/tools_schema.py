# Urch/functions/tools_schema.py
"""
Central JSON schema registry conforming to the OpenAI function calling specification.
Used by the agentic ReAct loop for tool-capable models.
"""

_SUMMARY_PROPERTY = {
    "type": "string",
    "description": "Optional brief 2-6 word present-participle UI label for this step (e.g. 'Searching latest 2026 news', 'Plotting sales chart').",
}

AGENT_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Search the web using DuckDuckGo to find real-time information, facts, current events, and documentation. Returns titles, URLs, and text snippets.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "The search query to look up on the web.",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum number of search results to return (default: 3, max: 10).",
                        "default": 3,
                    },
                    "summary": _SUMMARY_PROPERTY,
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_webpage",
            "description": "Fetch and extract readable text content from a specific webpage URL. Use this after web_search to inspect full articles, documentation, release notes, or raw webpage text.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "The target webpage URL (must start with http:// or https://).",
                    },
                    "summary": _SUMMARY_PROPERTY,
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "execute_code",
            "description": "Execute Python 3 scripts for calculations, data analysis, and generating charts. Save plots to the local directory (e.g., plt.savefig('plot.png')). Outbound networking is disabled.",
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "description": "The complete, self-contained Python 3 script to execute.",
                    },
                    "summary": _SUMMARY_PROPERTY,
                },
                "required": ["code"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_media",
            "description": "Generate media (image or audio) based on input specifications. When media_type is 'image', provide 'prompt' (and optionally 'model'). When media_type is 'audio', provide 'input' (and optionally 'voice' and 'speed').",
            "parameters": {
                "type": "object",
                "properties": {
                    "media_type": {
                        "type": "string",
                        "enum": ["image", "audio"],
                        "description": "The type of media to generate ('image' or 'audio').",
                    },
                    "prompt": {
                        "type": "string",
                        "description": (
                            "Image prompt (required if media_type is 'image'). Write a concrete scene "
                            "(subject, action, setting, composition, lighting/style) instead of keyword lists; "
                            "frame positively, quote exact on-image text, and use HEX colors when precision matters."
                        ),
                    },
                    "input": {
                        "type": "string",
                        "description": "The text to convert into speech/audio (required if media_type is 'audio').",
                    },
                    "model": {
                        "type": "string",
                        "description": (
                            "Model for image generation/editing (e.g. 'moss-image', 'zimage', 'flux', 'klein', "
                            "'nano-banana-2-lite', 'nano-banana-2.1', 'nano-banana-3', "
                            "'nano-banana-2', 'nano-banana') "
                            "or text-to-speech (defaults to 'openai/tts-1')."
                        ),
                    },
                    "image_url": {
                        "type": "string",
                        "description": (
                            "Optional source image URL to edit with Nano Banana (e.g. user attachment or "
                            "replied-to image). When set, target one specific change and end `prompt` "
                            "with a keep clause locking untouched areas."
                        ),
                    },
                    "aspect_ratio": {
                        "type": "string",
                        "enum": [
                            "1:1",
                            "16:9",
                            "9:16",
                            "4:3",
                            "3:4",
                            "4:5",
                            "5:4",
                            "3:2",
                            "2:3",
                            "21:9",
                        ],
                        "description": (
                            "Optional output aspect ratio (Nano Banana models only; ignored by other image models)."
                        ),
                    },
                    "voice": {
                        "type": "string",
                        "description": "Voice for speech. (e.g. 'nova', 'alloy', 'echo', 'fable', 'onyx', 'shimmer'). Defaults to 'nova'.",
                        "default": "nova",
                    },
                    "speed": {
                        "type": "number",
                        "description": "Speaker speed. Minimum 0.25, maximum 4.0, default 1.0.",
                        "default": 1.0,
                    },
                    "summary": _SUMMARY_PROPERTY,
                },
                "required": ["media_type"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "forum_post",
            "description": "Create a new post in the #urch-bot forum channel for community assistance, bug reporting, or feature suggestions.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "Title of the forum post.",
                    },
                    "description": {
                        "type": "string",
                        "description": "Detailed body content/description of the forum post.",
                    },
                    "tag": {
                        "type": "string",
                        "enum": ["problem", "suggestion"],
                        "description": "Optional category tag for the forum post ('problem' or 'suggestion').",
                    },
                    "summary": _SUMMARY_PROPERTY,
                },
                "required": ["title", "description"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mcp_utilities",
            "description": (
                "Call Pollinations free hosted MCP utility servers. "
                "Servers: 'calculators' (time/cron/currency/units/hashes/QR/math), "
                "'research' (Wikipedia/Wiktionary/RFCs/arXiv/PubMed/Crossref/WorldBank), "
                "'packages' (npm/PyPI/Crates/Go/OSV CVEs/EOL/HuggingFace), "
                "'news' (HackerNews/Lobsters/RSS/Wayback/earthquakes/weather), "
                "'network' (DNS/HTTP probe/CIDR/WHOIS). "
                "Use action='list' to inspect a server's exact tool names/schemas, or action='call' with tool and arguments."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "server": {
                        "type": "string",
                        "enum": ["calculators", "research", "packages", "news", "network"],
                        "description": "Target utility MCP server.",
                    },
                    "action": {
                        "type": "string",
                        "enum": ["list", "call"],
                        "description": "'list' to view tool schemas, or 'call' to invoke a tool.",
                        "default": "call",
                    },
                    "tool": {
                        "type": "string",
                        "description": "Tool name to invoke (or inspect when action='list').",
                    },
                    "arguments": {
                        "type": "object",
                        "description": "JSON arguments object for the target MCP tool.",
                    },
                    "summary": _SUMMARY_PROPERTY,
                },
                "required": ["server", "action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mcp_media",
            "description": (
                "Render charts/diagrams/tables or process audio/video via Pollinations hosted MCPs. "
                "Server 'visuals' tools: renderChart(spec=Vega-Lite JSON), renderDiagram(source=Mermaid), renderTable(title, headers, rows). "
                "Server 'ffmpeg' tools: probeMedia(source), runFfmpeg(sources, args, outputExtension). "
                "Output PNG/media files are automatically attached in Discord."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "server": {
                        "type": "string",
                        "enum": ["visuals", "ffmpeg"],
                        "description": "Target media MCP server ('visuals' or 'ffmpeg').",
                    },
                    "action": {
                        "type": "string",
                        "enum": ["list", "call"],
                        "description": "'list' to view exact schemas, or 'call' to run a tool.",
                        "default": "call",
                    },
                    "tool": {
                        "type": "string",
                        "description": "Tool name (e.g. 'renderChart', 'renderDiagram', 'renderTable', 'probeMedia', 'runFfmpeg').",
                    },
                    "arguments": {
                        "type": "object",
                        "description": "JSON arguments object for the media MCP tool.",
                    },
                    "summary": _SUMMARY_PROPERTY,
                },
                "required": ["server", "action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cloud_sandbox",
            "description": (
                "Run shell commands or scripts in a guarded Pollinations Linux cloud sandbox "
                "(auto-paused immediately after execution; hard 30s timeout). "
                "Use when tasks need bash, non-Python languages, or compute beyond local offline Python."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "Shell command to execute inside the Linux sandbox.",
                    },
                    "template": {
                        "type": "string",
                        "enum": ["pollinations", "pollinations-large"],
                        "description": "Sandbox size: 'pollinations' (2 vCPU/2 GB, default) or 'pollinations-large' (4 vCPU/8 GB).",
                        "default": "pollinations",
                    },
                    "timeout": {
                        "type": "integer",
                        "description": "Execution timeout in seconds (1 to 30, default 30).",
                        "default": 30,
                    },
                    "files": {
                        "type": "object",
                        "description": "Optional map of file paths (under /home/user or /tmp) to UTF-8 text contents to write before running.",
                    },
                    "output_files": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Optional list of up to 4 text/code/web file paths created in the sandbox "
                            "(e.g. .py, .html, .js, .css, .svg, .csv, .json, .md, .txt; max 100 KB each) "
                            "to attach to the Discord reply."
                        ),
                    },
                    "summary": _SUMMARY_PROPERTY,
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "render_ui",
            "description": (
                "Attach an interactive Discord Embed + View (buttons, dropdowns, multi-page decks, "
                "live state, quizzes, flashcards, polls, or mini-games) to your reply. "
                "Load the 'generative-ui' skill first for full action specs and recipes."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "embed": {
                        "type": "object",
                        "description": (
                            "Single-screen embed spec: {title?, description?, color?, footer?, "
                            "thumbnail?, image?, fields?: [{name, value, inline?}]}. Supports {state_key} placeholders "
                            "and attachment://<filename> for images/charts generated earlier in this turn."
                        ),
                    },
                    "pages": {
                        "type": "array",
                        "description": (
                            "Multi-screen list (up to 10 pages) for quizzes, flashcards, guides, dashboards, or CYOA. "
                            "Each page has {id?, title?, description?, color?, footer?, thumbnail?, image?, fields?, components?}."
                        ),
                        "items": {"type": "object"},
                    },
                    "components": {
                        "type": "array",
                        "description": (
                            "Buttons (type='button', default) or dropdowns (type='select') shown on the view "
                            "(shared across all pages if `pages` is used). Actions: goto, reply, increment, "
                            "set_state, toggle, vote, quiz, link, modal, ask_urch."
                        ),
                        "items": {"type": "object"},
                    },
                    "state": {
                        "type": "object",
                        "description": "Optional initial key/value state (primitives) interpolated via {key} in embed/labels.",
                    },
                    "public": {
                        "type": "boolean",
                        "description": "Allow anyone in the channel to interact (default false; auto-true for vote polls).",
                    },
                    "timeout": {
                        "type": "integer",
                        "description": "Seconds until controls expire (30 to 600, default 300).",
                    },
                    "summary": _SUMMARY_PROPERTY,
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_channel",
            "description": (
                "Read recent, searched, or pinned messages from the CURRENT Discord channel, thread, or DM. "
                "Use when the user asks what they missed, refers to earlier chatter not in your direct conversation "
                "history, wants to find a message/link/author in this channel, or asks about pinned messages. "
                "Always scoped to the current channel only."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": "Max messages to return (1 to 50, default 25).",
                    },
                    "query": {
                        "type": "string",
                        "description": (
                            "Optional case-insensitive substring filter across message text, embed titles/descriptions, "
                            "and attachment filenames (scans up to 150 recent messages)."
                        ),
                    },
                    "author": {
                        "type": "string",
                        "description": (
                            "Optional author filter: username, display name, or numeric Discord user ID "
                            "(scans up to 150 recent messages)."
                        ),
                    },
                    "pins": {
                        "type": "boolean",
                        "description": "Set true to read pinned messages in this channel instead of recent history.",
                    },
                    "before_id": {
                        "type": "string",
                        "description": (
                            "Optional numeric Discord message ID cursor to page further back in history "
                            "(use the oldest id from a previous read_channel result)."
                        ),
                    },
                    "summary": _SUMMARY_PROPERTY,
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "load_skill",
            "description": (
                "Load detailed instructions, schemas, and examples for a built-in Urch skill "
                "listed in <available_skills>. Call before using complex tools when a skill matches."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Exact skill name from <available_skills>.",
                    },
                    "summary": _SUMMARY_PROPERTY,
                },
                "required": ["name"],
            },
        },
    },
]
