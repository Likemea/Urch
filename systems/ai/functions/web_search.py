# systems/ai/functions/web_search.py
"""DuckDuckGo (ddgs) web search tool with bounded result count and output size."""

import asyncio

from ddgs import DDGS

MAX_SEARCH_RESULTS = 10
MAX_SEARCH_OUTPUT_CHARS = 5500


def _ddgs_search_sync(query: str, max_results: int = 3) -> list[dict]:
    results = []
    with DDGS() as ddgs:
        for r in ddgs.text(query, max_results=max_results):
            results.append(
                {
                    "title": r.get("title", "No Title"),
                    "url": r.get("href", ""),
                    "snippet": r.get("body", ""),
                }
            )
    return results


async def web_search(query: str, max_results: int = 3) -> str:
    """Search DuckDuckGo and return formatted titles, URLs, and snippets."""
    query = str(query or "").strip()
    if not query:
        return "Error: Empty search query provided."

    try:
        clamped_results = max(1, min(MAX_SEARCH_RESULTS, int(max_results)))
    except (ValueError, TypeError):
        clamped_results = 3

    try:
        raw_results = await asyncio.to_thread(_ddgs_search_sync, query, clamped_results)
        if not raw_results:
            return f"No search results found for query: '{query}'."

        formatted_entries = []
        for i, item in enumerate(raw_results, 1):
            title = item.get("title", "No title")
            url = item.get("url", "")
            snippet = item.get("snippet", "").strip()
            formatted_entries.append(f"[{i}] {title}\nURL: {url}\nSnippet: {snippet}")

        combined = "\n\n".join(formatted_entries)
        if len(combined) > MAX_SEARCH_OUTPUT_CHARS:
            combined = combined[:MAX_SEARCH_OUTPUT_CHARS] + "\n… (truncated)"
        return combined
    except Exception as e:
        return f"Error executing web search for '{query}': {str(e)}"
