---
name: cloud-sandbox
description: Decide between local offline Python (execute_code) and Pollinations Linux cloud sandboxes (cloud_sandbox), and avoid timeouts.
---
# Code Execution: Local Python vs Cloud Sandbox

## Pick the Right Runtime
1. **Default to `execute_code` (free, instant, offline Python 3)** for:
   - Math, statistics, simulations, JSON/CSV/text parsing, cryptography, algorithms, and `matplotlib` plots (`plt.savefig("plot.png")` auto-attaches to Discord).
2. **Use `cloud_sandbox` (metered Linux container, 30s hard timeout)** only when the task genuinely needs:
   - Bash/shell pipelines, non-Python languages (Node.js, Go, Rust, C/C++, bash tools), system packages, or multi-file project builds.
   - Prefer `template: "pollinations"` (2 vCPU / 2 GB) unless compilation or memory clearly requires `"pollinations-large"` (4 vCPU / 8 GB).

## Sandbox Best Practices
- Pass source files via the `files` dict using paths under `/home/user/` or `/tmp/` (no `..` traversal) instead of fragile heredocs in `command`.
- Keep commands deterministic and bounded well under 30s; avoid `apt-get update` or massive package installs that burn the timeout.
- Print concise summaries to stdout (output truncates at 3,500 chars).
