"""Module execution entrypoint for `python -m jira_mcp`."""

from __future__ import annotations

from jira_mcp.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
