"""Convenience entrypoint launching the DiscordBench web app directly on the Blind A/B Arena tab."""

from __future__ import annotations

import argparse

from benchmarks.discordbench.app import run_server


def main() -> None:
    parser = argparse.ArgumentParser(description="Launch DiscordBench directly on the Arena tab.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    run_server(port=args.port, open_browser=not args.no_browser, default_tab="arena")


if __name__ == "__main__":
    main()
