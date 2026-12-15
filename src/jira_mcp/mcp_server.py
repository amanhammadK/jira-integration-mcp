"""Stdio JSON-RPC 2.0 Model Context Protocol (MCP) server for Jira triage."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from typing import Any, TextIO

from jira_mcp import __version__
from jira_mcp.health import audit_sprint_health
from jira_mcp.jql import parse_timestamp, validate_jql
from jira_mcp.store import InvalidTransitionError, IssueNotFoundError, IssueStore, StoreError

SUPPORTED_PROTOCOL_VERSION = "2024-11-05"

JSONRPC_PARSE_ERROR = -32700
JSONRPC_INVALID_REQUEST = -32600
JSONRPC_METHOD_NOT_FOUND = -32601
JSONRPC_INVALID_PARAMS = -32602
JSONRPC_INTERNAL_ERROR = -32603

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "search_jql",
        "description": (
            "Search issues using JQL against the configured local JSON/SQLite store or live "
            "Jira REST API v3 backend. Supports project, status IN (...), priority, assignee, "
            "AND/OR/NOT, parentheses, relative dates, and ORDER BY."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "jql": {
                    "type": "string",
                    "description": "JQL filter and optional ORDER BY clause.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "default": 50,
                    "description": "Maximum number of issues to return.",
                },
                "start_at": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 0,
                    "description": "Zero-based pagination offset.",
                },
                "current_user": {
                    "type": "string",
                    "description": "Optional username used when evaluating currentUser() locally.",
                },
            },
            "required": ["jql"],
            "additionalProperties": False,
        },
        "annotations": {
            "title": "Search Issues by JQL",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "validate_jql",
        "description": (
            "Parse and validate a JQL query without executing it. Returns syntax diagnostics, "
            "semantic warnings, referenced fields, and normalized canonical JQL."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "jql": {
                    "type": "string",
                    "description": "JQL query string to validate.",
                },
                "strict": {
                    "type": "boolean",
                    "default": False,
                    "description": "Treat unknown JQL field names as validation errors.",
                },
            },
            "required": ["jql"],
            "additionalProperties": False,
        },
        "annotations": {
            "title": "Validate JQL Syntax",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "get_issue",
        "description": (
            "Retrieve full metadata, comments, and allowed workflow transitions for a single "
            "Jira issue by key (for example, ENG-101)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "issue_key": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Issue key such as ENG-101.",
                },
            },
            "required": ["issue_key"],
            "additionalProperties": False,
        },
        "annotations": {
            "title": "Get Issue Details",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "transition_issue",
        "description": (
            "Transition a Jira issue to a target workflow status. Protected by a dry-run guard "
            "by default (dry_run=true): previews the planned transition and validates allowed "
            "workflow paths without writing unless dry_run is explicitly set to false."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "issue_key": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Issue key to transition (for example, ENG-101).",
                },
                "target_status": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Target workflow status (for example, In Progress, Done).",
                },
                "comment": {
                    "type": "string",
                    "description": "Optional comment to record with the transition.",
                },
                "dry_run": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "When true (default), validate and preview without mutating the store."
                    ),
                },
            },
            "required": ["issue_key", "target_status"],
            "additionalProperties": False,
        },
        "annotations": {
            "title": "Transition Issue Status (Dry-Run Guarded)",
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "sprint_health",
        "description": (
            "Audit sprint health and flag unassigned high-priority bugs, mid-sprint scope creep, "
            "stale in-progress tickets, blockers, WIP overload, and unestimated active issues."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "sprint": {
                    "type": "string",
                    "description": "Sprint name or ID. Defaults to the active sprint.",
                },
                "project": {
                    "type": "string",
                    "description": "Optional project key filter (for example, ENG).",
                },
                "stale_days": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 3,
                    "description": "Days without update before an active issue is flagged stale.",
                },
                "scope_creep_grace_hours": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 24,
                    "description": "Hours after sprint start before added issues count as scope creep.",
                },
                "wip_limit_per_assignee": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 3,
                    "description": "Maximum active tickets per assignee before flagging WIP overload.",
                },
                "as_of": {
                    "type": "string",
                    "description": "Optional ISO-8601 reference timestamp for deterministic audits.",
                },
            },
            "additionalProperties": False,
        },
        "annotations": {
            "title": "Audit Sprint Health",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
]


def _jsonrpc_result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def _tool_result(payload: dict[str, Any], *, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
        "isError": is_error,
    }


class JiraMCPServer:
    """JSON-RPC 2.0 MCP server exposing Jira triage and JQL validation tools."""

    def __init__(self, store: IssueStore | None = None) -> None:
        self._store = store
        self._initialized = False
        self._tool_handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "search_jql": self._tool_search_jql,
            "validate_jql": self._tool_validate_jql,
            "get_issue": self._tool_get_issue,
            "transition_issue": self._tool_transition_issue,
            "sprint_health": self._tool_sprint_health,
        }

    def _require_store(self) -> IssueStore:
        if self._store is None:
            raise StoreError(
                "No issue store configured for this MCP server. Start with --store <path> "
                "or set JIRA_MCP_STORE / JIRA_BASE_URL."
            )
        return self._store

    def _tool_validate_jql(self, args: dict[str, Any]) -> dict[str, Any]:
        jql = args.get("jql")
        if not isinstance(jql, str):
            raise TypeError("'jql' must be a string")
        strict = bool(args.get("strict", False))
        result = validate_jql(jql, strict=strict)
        return _tool_result(result.to_dict(), is_error=not result.valid)

    def _tool_search_jql(self, args: dict[str, Any]) -> dict[str, Any]:
        jql = args.get("jql")
        if not isinstance(jql, str):
            raise TypeError("'jql' must be a string")
        limit = args.get("limit", 50)
        start_at = args.get("start_at", 0)
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            raise ValueError("'limit' must be a positive integer")
        if not isinstance(start_at, int) or isinstance(start_at, bool) or start_at < 0:
            raise ValueError("'start_at' must be a non-negative integer")
        current_user = args.get("current_user")
        if current_user is not None and not isinstance(current_user, str):
            raise TypeError("'current_user' must be a string")

        store = self._require_store()
        res = store.search(jql, limit=limit, start_at=start_at, current_user=current_user)
        return _tool_result(res, is_error=False)

    def _tool_get_issue(self, args: dict[str, Any]) -> dict[str, Any]:
        issue_key = args.get("issue_key")
        if not isinstance(issue_key, str) or not issue_key.strip():
            raise ValueError("'issue_key' must be a non-empty string")
        store = self._require_store()
        issue = store.get_issue(issue_key)
        payload = issue.to_dict()
        payload["available_transitions"] = store.list_transitions(issue.key)
        return _tool_result(payload, is_error=False)

    def _tool_transition_issue(self, args: dict[str, Any]) -> dict[str, Any]:
        issue_key = args.get("issue_key")
        target_status = args.get("target_status")
        if not isinstance(issue_key, str) or not issue_key.strip():
            raise ValueError("'issue_key' must be a non-empty string")
        if not isinstance(target_status, str) or not target_status.strip():
            raise ValueError("'target_status' must be a non-empty string")

        comment = args.get("comment")
        if comment is not None and not isinstance(comment, str):
            raise TypeError("'comment' must be a string")

        dry_run = args.get("dry_run", True)
        if not isinstance(dry_run, bool):
            raise TypeError("'dry_run' must be a boolean")

        store = self._require_store()
        res = store.transition_issue(issue_key, target_status, comment=comment, dry_run=dry_run)
        is_err = not res.get("valid_transition", True)
        return _tool_result(res, is_error=is_err)

    def _tool_sprint_health(self, args: dict[str, Any]) -> dict[str, Any]:
        sprint_name = args.get("sprint")
        project = args.get("project")
        stale_days = args.get("stale_days", 3)
        grace_hours = args.get("scope_creep_grace_hours", 24)
        wip_limit = args.get("wip_limit_per_assignee", 3)
        as_of_raw = args.get("as_of")

        if sprint_name is not None and not isinstance(sprint_name, str):
            raise TypeError("'sprint' must be a string")
        if project is not None and not isinstance(project, str):
            raise TypeError("'project' must be a string")
        if not isinstance(stale_days, int) or isinstance(stale_days, bool) or stale_days < 1:
            raise ValueError("'stale_days' must be a positive integer")
        if not isinstance(grace_hours, int) or isinstance(grace_hours, bool) or grace_hours < 0:
            raise ValueError("'scope_creep_grace_hours' must be a non-negative integer")
        if not isinstance(wip_limit, int) or isinstance(wip_limit, bool) or wip_limit < 1:
            raise ValueError("'wip_limit_per_assignee' must be a positive integer")

        as_of_dt = None
        if as_of_raw is not None:
            if not isinstance(as_of_raw, str):
                raise TypeError("'as_of' must be an ISO-8601 timestamp string")
            as_of_dt = parse_timestamp(as_of_raw)
            if as_of_dt is None:
                raise ValueError(f"Invalid 'as_of' timestamp: {as_of_raw!r}")

        store = self._require_store()
        sprint_obj, issues = store.get_sprint_context(sprint=sprint_name, project=project)
        report = audit_sprint_health(
            issues,
            sprint=sprint_obj,
            as_of=as_of_dt,
            stale_days=stale_days,
            scope_creep_grace_hours=grace_hours,
            wip_limit_per_assignee=wip_limit,
        )
        return _tool_result(report, is_error=False)

    def handle_request(self, message: Any) -> dict[str, Any] | None:
        """Process a single decoded JSON-RPC 2.0 message; return response dict or None for notifications."""
        if not isinstance(message, dict):
            return _jsonrpc_error(None, JSONRPC_INVALID_REQUEST, "Request must be a JSON object")

        if message.get("jsonrpc") != "2.0":
            return _jsonrpc_error(
                message.get("id"),
                JSONRPC_INVALID_REQUEST,
                "Invalid Request: 'jsonrpc' must be '2.0'",
            )

        method = message.get("method")
        if not isinstance(method, str) or not method:
            return _jsonrpc_error(
                message.get("id"),
                JSONRPC_INVALID_REQUEST,
                "Invalid Request: 'method' must be a non-empty string",
            )

        is_notification = "id" not in message
        req_id = message.get("id")
        params = message.get("params")
        if params is None:
            params = {}
        elif not isinstance(params, dict):
            if is_notification:
                return None
            return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "'params' must be an object")

        # Notifications do not receive JSON-RPC responses
        if method == "notifications/initialized":
            self._initialized = True
            return None
        if method.startswith("notifications/"):
            return None

        if method == "initialize":
            client_proto = params.get("protocolVersion")
            negotiated = (
                client_proto
                if isinstance(client_proto, str) and client_proto
                else SUPPORTED_PROTOCOL_VERSION
            )
            return _jsonrpc_result(
                req_id,
                {
                    "protocolVersion": negotiated,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {
                        "name": "jira-integration-mcp",
                        "version": __version__,
                    },
                },
            )

        if method == "ping":
            return _jsonrpc_result(req_id, {})

        if method == "tools/list":
            return _jsonrpc_result(req_id, {"tools": TOOL_DEFINITIONS})

        if method == "tools/call":
            tool_name = params.get("name")
            arguments = params.get("arguments", {})
            if not isinstance(tool_name, str) or not tool_name:
                return _jsonrpc_error(
                    req_id, JSONRPC_INVALID_PARAMS, "tools/call requires string 'name'"
                )
            if not isinstance(arguments, dict):
                return _jsonrpc_error(
                    req_id, JSONRPC_INVALID_PARAMS, "tools/call 'arguments' must be an object"
                )
            handler = self._tool_handlers.get(tool_name)
            if handler is None:
                return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, f"Unknown tool: {tool_name}")
            try:
                result = handler(arguments)
                return _jsonrpc_result(req_id, result)
            except (TypeError, ValueError) as exc:
                return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, str(exc))
            except (IssueNotFoundError, InvalidTransitionError, StoreError) as exc:
                return _jsonrpc_result(
                    req_id,
                    _tool_result({"error": str(exc)}, is_error=True),
                )
            except (OSError, RuntimeError) as exc:  # pragma: no cover - defensive fallback
                return _jsonrpc_error(req_id, JSONRPC_INTERNAL_ERROR, f"Internal error: {exc}")

        if is_notification:
            return None
        return _jsonrpc_error(req_id, JSONRPC_METHOD_NOT_FOUND, f"Method not found: {method}")

    def serve(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        """Run the stdio JSON-RPC 2.0 loop until EOF."""
        in_stream = stdin or sys.stdin
        out_stream = stdout or sys.stdout

        while True:
            line = in_stream.readline()
            if not line:
                break
            stripped = line.strip()
            if not stripped:
                continue

            use_content_length = False
            raw_payload = stripped

            # Optional LSP-style Content-Length framing support alongside MCP newline JSON
            if stripped.lower().startswith("content-length:"):
                use_content_length = True
                try:
                    content_len = int(stripped.split(":", 1)[1].strip())
                except ValueError:
                    resp = _jsonrpc_error(
                        None, JSONRPC_PARSE_ERROR, "Invalid Content-Length header"
                    )
                    self._write_message(out_stream, resp, framed=False)
                    continue
                # Consume remaining headers until blank line
                while True:
                    hdr = in_stream.readline()
                    if not hdr or hdr in {"\r\n", "\n"}:
                        break
                raw_payload = in_stream.read(content_len)
                if not raw_payload:
                    break

            try:
                decoded = json.loads(raw_payload)
            except json.JSONDecodeError as exc:
                resp = _jsonrpc_error(None, JSONRPC_PARSE_ERROR, f"Parse error: {exc.msg}")
                self._write_message(out_stream, resp, framed=use_content_length)
                continue

            response = self.handle_request(decoded)
            if response is not None:
                self._write_message(out_stream, response, framed=use_content_length)

    @staticmethod
    def _write_message(out_stream: TextIO, payload: dict[str, Any], *, framed: bool) -> None:
        encoded = json.dumps(payload, separators=(",", ":"))
        if framed:
            byte_len = len(encoded.encode("utf-8"))
            out_stream.write(f"Content-Length: {byte_len}\r\n\r\n{encoded}")
        else:
            out_stream.write(encoded + "\n")
        out_stream.flush()
