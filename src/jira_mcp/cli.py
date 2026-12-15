"""Command-line interface for jira-mcp."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from jira_mcp import __version__
from jira_mcp.formatting import (
    format_issue_detail,
    format_search_table,
    format_sprint_health,
    format_transition_result,
    format_validation,
)
from jira_mcp.health import audit_sprint_health
from jira_mcp.jql import parse_timestamp, validate_jql
from jira_mcp.mcp_server import JiraMCPServer
from jira_mcp.store import (
    InvalidTransitionError,
    IssueNotFoundError,
    StoreError,
    create_store,
    write_sample_store,
)


def _add_store_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--store",
        help="Path to local JSON (.json) or SQLite (.db/.sqlite) issue store. Falls back to JIRA_MCP_STORE or JIRA_BASE_URL.",
    )
    parser.add_argument(
        "--backend",
        choices=["auto", "json", "sqlite", "jira"],
        default="auto",
        help="Storage backend selection (default: auto).",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jira-mcp",
        description="JQL validator, local-first Jira triage MCP server, and sprint-health auditor.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="command", required=True)

    # validate
    p_val = sub.add_parser("validate", help="Validate JQL syntax and field semantics.")
    p_val.add_argument("jql", help="JQL query string to validate.")
    p_val.add_argument(
        "--strict",
        action="store_true",
        help="Treat unknown JQL fields as errors instead of warnings.",
    )
    p_val.add_argument("--json", action="store_true", help="Emit JSON output.")

    # search
    p_search = sub.add_parser("search", help="Search issues with a JQL query.")
    p_search.add_argument("jql", help="JQL query string.")
    _add_store_args(p_search)
    p_search.add_argument(
        "--limit", type=int, default=50, help="Max issues to return (default: 50)."
    )
    p_search.add_argument("--start-at", type=int, default=0, help="Pagination offset (default: 0).")
    p_search.add_argument("--current-user", help="Username for local currentUser() evaluation.")
    p_search.add_argument("--json", action="store_true", help="Emit JSON output.")

    # get
    p_get = sub.add_parser("get", help="Fetch details and allowed transitions for an issue.")
    p_get.add_argument("issue_key", help="Issue key (e.g. ENG-101).")
    _add_store_args(p_get)
    p_get.add_argument("--json", action="store_true", help="Emit JSON output.")

    # transition
    p_tr = sub.add_parser(
        "transition",
        help="Transition an issue status (dry-run by default; pass --execute to mutate).",
    )
    p_tr.add_argument("issue_key", help="Issue key (e.g. ENG-101).")
    p_tr.add_argument("target_status", help="Target workflow status (e.g. 'In Progress').")
    _add_store_args(p_tr)
    p_tr.add_argument("--comment", help="Optional comment to attach to the transition.")
    p_tr.add_argument(
        "--execute",
        action="store_true",
        help="Disable dry-run guard and apply the transition.",
    )
    p_tr.add_argument("--json", action="store_true", help="Emit JSON output.")

    # health
    p_health = sub.add_parser(
        "health",
        help="Audit sprint health (unassigned high-priority bugs, scope creep, stale tickets).",
    )
    _add_store_args(p_health)
    p_health.add_argument("--sprint", help="Sprint name or ID (defaults to active sprint).")
    p_health.add_argument("--project", help="Optional project key filter.")
    p_health.add_argument(
        "--stale-days",
        type=int,
        default=3,
        help="Days without update before an active issue is stale (default: 3).",
    )
    p_health.add_argument(
        "--grace-hours",
        type=int,
        default=24,
        help="Hours after sprint start before added issues count as scope creep (default: 24).",
    )
    p_health.add_argument(
        "--wip-limit",
        type=int,
        default=3,
        help="Max active issues per assignee before WIP warning (default: 3).",
    )
    p_health.add_argument("--as-of", help="ISO-8601 timestamp for deterministic evaluation.")
    p_health.add_argument(
        "--fail-below",
        type=int,
        default=None,
        help="Exit with code 3 if the sprint health score is below this threshold (0-100).",
    )
    p_health.add_argument("--json", action="store_true", help="Emit JSON output.")

    # init-store
    p_init = sub.add_parser(
        "init-store",
        help="Generate a sample local JSON or SQLite issue store for offline triage.",
    )
    p_init.add_argument("path", help="Destination path for the local store file.")
    p_init.add_argument(
        "--format",
        choices=["json", "sqlite"],
        default=None,
        help="Store format (inferred from extension if omitted).",
    )
    p_init.add_argument("--force", action="store_true", help="Overwrite an existing file.")

    # serve
    p_serve = sub.add_parser(
        "serve",
        help="Run the stdio JSON-RPC 2.0 MCP server.",
    )
    _add_store_args(p_serve)

    return parser


def _emit_json(payload: object) -> None:
    print(json.dumps(payload, indent=2))


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "validate":
            res = validate_jql(args.jql, strict=args.strict)
            if args.json:
                _emit_json(res.to_dict())
            else:
                print(format_validation(res))
            return 0 if res.valid else 2

        if args.command == "init-store":
            from pathlib import Path

            target = Path(args.path)
            if target.exists() and not args.force:
                print(
                    f"Error: {target} already exists. Pass --force to overwrite.",
                    file=sys.stderr,
                )
                return 1
            fmt = args.format
            if fmt is None:
                fmt = (
                    "sqlite" if target.suffix.lower() in {".db", ".sqlite", ".sqlite3"} else "json"
                )
            written = write_sample_store(target, fmt=fmt)
            print(f"Initialized {fmt} sample store at {written}")
            return 0

        if args.command == "serve":
            store = None
            if args.store or args.backend != "auto":
                store = create_store(store_path=args.store, backend=args.backend)
            else:
                try:
                    store = create_store(store_path=None, backend="auto")
                except StoreError:
                    store = None
            server = JiraMCPServer(store=store)
            server.serve()
            return 0

        store = create_store(store_path=args.store, backend=args.backend)

        if args.command == "search":
            res = store.search(
                args.jql,
                limit=args.limit,
                start_at=args.start_at,
                current_user=args.current_user,
            )
            if args.json:
                _emit_json(res)
            else:
                print(format_search_table(res))
            return 0

        if args.command == "get":
            issue = store.get_issue(args.issue_key)
            transitions = store.list_transitions(issue.key)
            if args.json:
                payload = issue.to_dict()
                payload["available_transitions"] = transitions
                _emit_json(payload)
            else:
                print(format_issue_detail(issue, transitions))
            return 0

        if args.command == "transition":
            dry_run = not args.execute
            res = store.transition_issue(
                args.issue_key,
                args.target_status,
                comment=args.comment,
                dry_run=dry_run,
            )
            if args.json:
                _emit_json(res)
            else:
                print(format_transition_result(res))
            return 0 if res.get("valid_transition", True) else 1

        if args.command == "health":
            as_of_dt = None
            if args.as_of:
                as_of_dt = parse_timestamp(args.as_of)
                if as_of_dt is None:
                    print(f"Error: Invalid --as-of timestamp: {args.as_of}", file=sys.stderr)
                    return 2
            sprint_obj, issues = store.get_sprint_context(sprint=args.sprint, project=args.project)
            report = audit_sprint_health(
                issues,
                sprint=sprint_obj,
                as_of=as_of_dt,
                stale_days=args.stale_days,
                scope_creep_grace_hours=args.grace_hours,
                wip_limit_per_assignee=args.wip_limit,
            )
            if args.json:
                _emit_json(report)
            else:
                print(format_sprint_health(report))
            if args.fail_below is not None and report["health_score"] < args.fail_below:
                return 3
            return 0

    except (IssueNotFoundError, InvalidTransitionError, StoreError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
