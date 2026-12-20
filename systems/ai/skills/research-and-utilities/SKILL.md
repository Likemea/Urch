---
name: research-and-utilities
description: Pick the right free MCP utility server (calculators, research, packages, news, network) vs web_search/fetch_webpage without guessing tool names.
---
# Research & Free Utility MCPs (`mcp_utilities`)

Prefer free, structured `mcp_utilities` servers over scraping with `web_search`/`fetch_webpage` whenever the domain matches:

| Need | Server | Examples |
| :--- | :--- | :--- |
| Math, timezones, cron, QR, currency, units, hashes, WCAG | `calculators` | Timezone conversions, cron explanations, exchange rates |
| Encyclopedia, papers, standards, books, macro stats | `research` | Wikipedia, Wiktionary, RFCs, arXiv, PubMed, World Bank |
| Package versions, CVEs, EOL dates, licenses, HF models | `packages` | npm, PyPI, Crates, Go, OSV vulnerabilities, endoflife.date |
| Tech feeds, RSS, archives, earthquakes, weather alerts | `news` | Hacker News, Lobsters, Wayback snapshots, USGS |
| DNS, HTTP headers/redirects, CIDR math, WHOIS/RDAP | `network` | Domain/IP inspection, subnetting |

## Workflow
1. **Never guess exact MCP tool names or argument schemas.** Call `mcp_utilities(server="<name>", action="list")` first if you have not already seen that server's tool list in this turn.
2. **Batch read-only lookups** in parallel when checking multiple independent facts.
3. Fall back to `web_search` + `fetch_webpage` for general web queries, niche docs, or recent events not covered by the 5 utility packs.
