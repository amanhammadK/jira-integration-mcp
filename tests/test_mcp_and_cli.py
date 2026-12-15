"""End-to-end tests for the stdio JSON-RPC 2.0 MCP server and CLI subcommands."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

from jira_mcp.cli import main
from jira_mcp.mcp_server import (
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    JSONRPC_METHOD_NOT_FOUND,
    JSONRPC_PARSE_ERROR,
    JiraMCPServer,
)
from jira_mcp.store import JsonIssueStore, write_sample_store


def _run_mcp_session(store_path: Path, messages: list[str]) -> list[dict]:
    store = JsonIssueStore(store_path)
    server = JiraMCPServer(store=store)
    stdin = io.StringIO("\n".join(messages) + "\n")
    stdout = io.StringIO()
    server.serve(stdin=stdin, stdout=stdout)
    lines = [line for line in stdout.getvalue().splitlines() if line.strip()]
    return [json.loads(line) for line in lines]


def test_mcp_protocol_end_to_end_newline_jsonrpc(tmp_path: Path):
    store_path = write_sample_store(tmp_path / "local.json", fmt="json")

    messages = [
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1.0"},
                },
            }
        ),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "validate_jql",
                    "arguments": {"jql": 'project = ENG AND status IN ("To Do", "In Progress")'},
                },
            }
        ),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "search_jql",
                    "arguments": {
                        "jql": "project = ENG AND priority != Low ORDER BY priority DESC",
                        "limit": 3,
                    },
                },
            }
        ),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "get_issue", "arguments": {"issue_key": "ENG-101"}},
            }
        ),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "transition_issue",
                    "arguments": {"issue_key": "ENG-101", "target_status": "In Progress"},
                },
            }
        ),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {
                    "name": "transition_issue",
                    "arguments": {
                        "issue_key": "ENG-101",
                        "target_status": "In Progress",
                        "dry_run": False,
                        "comment": "Triaged via MCP",
                    },
                },
            }
        ),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {
                    "name": "sprint_health",
                    "arguments": {"sprint": "Sprint 42", "as_of": "2026-06-10T12:00:00Z"},
                },
            }
        ),
    ]

    responses = _run_mcp_session(store_path, messages)
    # 9 requests with IDs -> 9 responses (notifications/initialized emits nothing)
    assert [r["id"] for r in responses] == [1, 2, 3, 4, 5, 6, 7, 8, 9]

    # 1. initialize
    init_res = responses[0]["result"]
    assert init_res["protocolVersion"] == "2024-11-05"
    assert init_res["serverInfo"]["name"] == "jira-integration-mcp"
    assert "tools" in init_res["capabilities"]

    # 2. ping
    assert responses[1]["result"] == {}

    # 3. tools/list + annotations
    tools = {t["name"]: t for t in responses[2]["result"]["tools"]}
    assert set(tools.keys()) == {
        "search_jql",
        "validate_jql",
        "get_issue",
        "transition_issue",
        "sprint_health",
    }
    assert tools["search_jql"]["annotations"]["readOnlyHint"] is True
    assert tools["search_jql"]["annotations"]["destructiveHint"] is False
    assert tools["transition_issue"]["annotations"]["readOnlyHint"] is False
    assert tools["transition_issue"]["annotations"]["destructiveHint"] is True

    # 4. validate_jql
    val_payload = json.loads(responses[3]["result"]["content"][0]["text"])
    assert val_payload["valid"] is True
    assert responses[3]["result"]["isError"] is False

    # 5. search_jql
    search_payload = json.loads(responses[4]["result"]["content"][0]["text"])
    assert len(search_payload["issues"]) == 3
    assert search_payload["issues"][0]["key"] == "ENG-101"

    # 6. get_issue
    issue_payload = json.loads(responses[5]["result"]["content"][0]["text"])
    assert issue_payload["key"] == "ENG-101"
    assert "In Progress" in issue_payload["available_transitions"]

    # 7. transition_issue default dry-run
    dry_payload = json.loads(responses[6]["result"]["content"][0]["text"])
    assert dry_payload["dry_run"] is True
    assert dry_payload["applied"] is False

    # 8. transition_issue execute
    exec_payload = json.loads(responses[7]["result"]["content"][0]["text"])
    assert exec_payload["dry_run"] is False
    assert exec_payload["applied"] is True
    assert JsonIssueStore(store_path).get_issue("ENG-101").status == "In Progress"

    # 9. sprint_health
    health_payload = json.loads(responses[8]["result"]["content"][0]["text"])
    assert health_payload["sprint"]["name"] == "Sprint 42"
    assert len(health_payload["findings"]["scope_creep"]) == 1


def test_mcp_jsonrpc_error_handling_and_content_length_framing(tmp_path: Path):
    store_path = write_sample_store(tmp_path / "local.json", fmt="json")
    responses = _run_mcp_session(
        store_path,
        [
            "{not valid json",
            json.dumps({"jsonrpc": "1.0", "id": 10, "method": "ping"}),
            json.dumps({"jsonrpc": "2.0", "id": 11, "method": "unknown/method"}),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 12,
                    "method": "tools/call",
                    "params": {"name": "no_such_tool", "arguments": {}},
                }
            ),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 13,
                    "method": "tools/call",
                    "params": {"name": "get_issue", "arguments": {}},
                }
            ),
        ],
    )
    assert responses[0]["error"]["code"] == JSONRPC_PARSE_ERROR
    assert responses[1]["error"]["code"] == JSONRPC_INVALID_REQUEST
    assert responses[2]["error"]["code"] == JSONRPC_METHOD_NOT_FOUND
    assert responses[3]["error"]["code"] == JSONRPC_INVALID_PARAMS
    assert responses[4]["error"]["code"] == JSONRPC_INVALID_PARAMS

    # Also verify Content-Length framed transport round-trip
    body = json.dumps({"jsonrpc": "2.0", "id": 99, "method": "ping"})
    framed_in = io.StringIO(f"Content-Length: {len(body.encode('utf-8'))}\r\n\r\n{body}")
    framed_out = io.StringIO()
    JiraMCPServer(store=JsonIssueStore(store_path)).serve(stdin=framed_in, stdout=framed_out)
    out_text = framed_out.getvalue()
    assert out_text.startswith("Content-Length: ")
    _, json_part = out_text.split("\r\n\r\n", 1)
    assert json.loads(json_part) == {"jsonrpc": "2.0", "id": 99, "result": {}}


def test_mcp_serve_subprocess_stdio(tmp_path: Path):
    store_path = write_sample_store(tmp_path / "sub.db", fmt="sqlite")
    req_lines = (
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        + "\n"
    )
    proc = subprocess.run(
        [sys.executable, "-m", "jira_mcp", "serve", "--store", str(store_path)],
        input=req_lines,
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    assert len(lines) == 2
    assert lines[0]["result"]["serverInfo"]["name"] == "jira-integration-mcp"
    assert len(lines[1]["result"]["tools"]) == 5


def test_cli_subcommands_and_exit_codes(tmp_path: Path, capsys):
    store_file = tmp_path / "triage.json"
    assert main(["init-store", str(store_file)]) == 0
    assert store_file.exists()

    # Duplicate init-store without --force fails with code 1
    assert main(["init-store", str(store_file)]) == 1
    capsys.readouterr()

    # validate valid -> 0, invalid -> 2
    assert main(["validate", 'project = ENG AND status IN ("To Do")', "--json"]) == 0
    val_out = json.loads(capsys.readouterr().out)
    assert val_out["valid"] is True

    assert main(["validate", "status IN ()"]) == 2
    capsys.readouterr()

    # search JSON
    assert (
        main(
            ["search", "project = ENG AND assignee IS EMPTY", "--store", str(store_file), "--json"]
        )
        == 0
    )
    search_out = json.loads(capsys.readouterr().out)
    assert search_out["total"] == 1
    assert search_out["issues"][0]["key"] == "ENG-101"

    # get text & missing issue -> exit 1
    assert main(["get", "ENG-101", "--store", str(store_file)]) == 0
    assert "ENG-101:" in capsys.readouterr().out
    assert main(["get", "ENG-999", "--store", str(store_file)]) == 1
    capsys.readouterr()

    # transition dry-run (default) vs --execute
    assert main(["transition", "ENG-101", "In Progress", "--store", str(store_file), "--json"]) == 0
    tr_dry = json.loads(capsys.readouterr().out)
    assert tr_dry["dry_run"] is True
    assert tr_dry["applied"] is False

    assert (
        main(
            [
                "transition",
                "ENG-101",
                "In Progress",
                "--store",
                str(store_file),
                "--execute",
                "--json",
            ]
        )
        == 0
    )
    tr_exec = json.loads(capsys.readouterr().out)
    assert tr_exec["applied"] is True

    # health with --fail-below triggers exit code 3 on risky sprint
    rc = main(
        [
            "health",
            "--store",
            str(store_file),
            "--sprint",
            "Sprint 42",
            "--as-of",
            "2026-06-10T12:00:00Z",
            "--fail-below",
            "90",
            "--json",
        ]
    )
    assert rc == 3
    health_out = json.loads(capsys.readouterr().out)
    assert health_out["health_score"] < 90
