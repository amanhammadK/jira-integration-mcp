# jira-integration-mcp

JQL validator, local-first Jira triage MCP server, and sprint-health auditor with dry-run mutation guards.

Built on the Python 3.10+ standard library with zero mandatory runtime dependencies. Runs against both live Jira Cloud REST API v3 instances and local JSON/SQLite issue stores for offline triage, CI checks, and deterministic testing.

## Architecture

```
                +-------------------------------------+
                |   MCP Client (stdio JSON-RPC 2.0)   |
                |      or CLI (`jira-mcp <cmd>`)      |
                +------------------+------------------+
                                   |
                                   v
      +-----------------------------------------------------------+
      |                    jira_mcp Core                          |
      |  +-------------------+  +------------------------------+  |
      |  | Pure-Python JQL   |  | Sprint-Health Auditor        |  |
      |  | Lexer -> AST ->   |  | - unassigned high-prio bugs  |  |
      |  | Validator & Eval  |  | - mid-sprint scope creep     |  |
      |  +-------------------+  | - stale in-progress tickets  |  |
      |                         | - blockers & WIP overload    |  |
      |  +-------------------+  +------------------------------+  |
      |  | Dry-Run Guarded   |                                    |
      |  | Transition Engine |  (dry_run=true by default)         |
      |  +-------------------+                                    |
      +-------------+----------------------+----------------------+
                    |                      |
                    v                      v
        +-----------------------+  +-----------------------+
        | Local Issue Store     |  | Jira REST API v3      |
        | JSON (.json) or       |  | Basic / Bearer Auth   |
        | SQLite (.db/.sqlite)  |  | (urllib stdlib)       |
        +-----------------------+  +-----------------------+
```

## Installation

Install directly from GitHub:

```bash
pip install git+https://github.com/amanhammadK/jira-integration-mcp.git
```

For local development:

```bash
git clone https://github.com/amanhammadK/jira-integration-mcp.git
cd jira-integration-mcp
pip install -e ".[dev]"
```

## Quick Start (Local-First Mode)

Generate a sample local JSON or SQLite store to test queries, transitions, and sprint audits offline:

```bash
jira-mcp init-store ./triage.json
```

### 1. Validate JQL Syntax and Normalize Queries

```bash
jira-mcp validate "project = ENG and status in ('To Do', 'In Progress') and priority != Low order by priority desc"
```

Sample output:

```text
JQL Validation: VALID
Normalized:     project = ENG AND status IN ("To Do", "In Progress") AND priority != Low ORDER BY priority DESC
Fields:         project, status, priority
Order By:       priority DESC
```

### 2. Search Issues Locally or Against Jira

```bash
jira-mcp search 'project = ENG AND status IN ("To Do", "In Progress") AND priority != Low ORDER BY priority DESC' --store ./triage.json
```

Sample output:

```text
Matched 3 issue(s) [backend=json]
KEY        TYPE     PRIORITY  STATUS        ASSIGNEE        SUMMARY
-------------------------------------------------------------------
ENG-101    Bug      Highest   To Do         Unassigned      Webhook retry worker drops idempotency key on 502
ENG-102    Bug      High      In Progress   alice.chen      Connection pool leaks sockets during Postgres failover
ENG-105    Task     High      To Do         devon.park      Backfill missing invoice PDFs for EU enterprise accounts
```

### 3. Dry-Run Guarded Workflow Transitions

Transitions default to dry-run mode and validate allowed workflow transitions without writing changes:

```bash
jira-mcp transition ENG-101 "In Progress" --store ./triage.json --comment "Investigating 502 retries"
```

Sample output:

```text
Transition [DRY-RUN]: ENG-101 (To Do -> In Progress)
Detail:      Dry-run mode active: no changes written. Pass dry_run=false (or --execute) to apply.
Comment:     Investigating 502 retries
Allowed:     In Progress, Blocked, Won't Do
```

Pass `--execute` to apply the transition and record the audit entry:

```bash
jira-mcp transition ENG-101 "In Progress" --store ./triage.json --comment "Investigating 502 retries" --execute
```

### 4. Audit Sprint Health

```bash
jira-mcp health --store ./triage.json --sprint "Sprint 42" --as-of 2026-06-10T12:00:00Z
```

Sample output:

```text
Sprint Health Audit: Sprint 42 (as of 2026-06-10T12:00:00Z)
Health Score: 35/100  |  Risk Level: CRITICAL
Progress:     1/6 issues (16.7%) | 3/26 pts (11.5%)

Findings:
  - Unassigned high-priority bugs: 1
      * ENG-101 [Highest] Webhook retry worker drops idempotency key on 502
  - Scope creep additions:         1 (5 pts, 16.7% of sprint)
      * ENG-105 (+101.0h after start) Backfill missing invoice PDFs for EU enterprise accounts
  - Stale in-progress tickets:     2
      * ENG-102 [In Progress, 7.2d stale, owner=alice.chen] Connection pool leaks sockets during Postgres failover
      * ENG-106 [Blocked, 6.0d stale, owner=marcus.reed] Migrate webhook signing secret rotation to KMS envelope
  - Blocked tickets:               1
      * ENG-106 [Medium] Migrate webhook signing secret rotation to KMS envelope
  - Unestimated active issues:     1
      * ENG-106 [Blocked] Migrate webhook signing secret rotation to KMS envelope

Recommendations:
  - Assign owners immediately to high-priority bug(s): ENG-101.
  - Triage stale in-progress ticket(s) inactive for >= 3d: ENG-102, ENG-106.
  - Review mid-sprint scope additions (1 issue(s), 5 pts): ENG-105.
  - Escalate blocker dependencies on: ENG-106.
  - Add story point estimates to active issue(s): ENG-106.
```

## MCP Server Mode (Stdio JSON-RPC 2.0)

Start the stdio MCP server against a local store or live Jira Cloud credentials:

```bash
jira-mcp serve --store ./triage.json
```

Example MCP client configuration:

```json
{
  "mcpServers": {
    "jira": {
      "command": "jira-mcp",
      "args": ["serve", "--store", "/path/to/triage.db"]
    }
  }
}
```

To connect to a live Jira Cloud instance instead of a local store, set environment variables and omit `--store`:

```bash
export JIRA_BASE_URL="https://your-org.atlassian.net"
export JIRA_EMAIL="you@your-org.com"
export JIRA_API_TOKEN="your-api-token"
jira-mcp serve --backend jira
```

### Exposed MCP Tools

| Tool | Read-Only | Destructive | Description |
| --- | --- | --- | --- |
| `search_jql` | `true` | `false` | Evaluate JQL against local JSON/SQLite store or Jira REST API v3 |
| `validate_jql` | `true` | `false` | Parse and validate JQL syntax, fields, operators, and return normalized JQL |
| `get_issue` | `true` | `false` | Fetch full issue metadata, comments, and allowed transitions |
| `transition_issue` | `false` | `true` | Transition workflow status; guarded by `dry_run=true` by default |
| `sprint_health` | `true` | `false` | Audit sprint risks (unassigned high-priority bugs, scope creep, stale tickets) |

## CLI Reference

| Subcommand | Key Flags | Exit Codes |
| --- | --- | --- |
| `jira-mcp validate <jql>` | `--strict`, `--json` | `0` valid, `2` invalid JQL |
| `jira-mcp search <jql>` | `--store`, `--backend`, `--limit`, `--start-at`, `--current-user`, `--json` | `0` ok, `1` store/query error |
| `jira-mcp get <issue_key>` | `--store`, `--backend`, `--json` | `0` found, `1` not found/error |
| `jira-mcp transition <key> <status>` | `--store`, `--comment`, `--execute`, `--json` | `0` valid/applied, `1` blocked/error |
| `jira-mcp health` | `--store`, `--sprint`, `--project`, `--stale-days`, `--grace-hours`, `--wip-limit`, `--as-of`, `--fail-below`, `--json` | `0` ok, `1` error, `2` bad timestamp, `3` below `--fail-below` |
| `jira-mcp init-store <path>` | `--format json\|sqlite`, `--force` | `0` created, `1` file exists |
| `jira-mcp serve` | `--store`, `--backend auto\|json\|sqlite\|jira` | `0` clean EOF shutdown |

## Supported JQL Grammar

- Operators: `=`, `!=`, `<`, `<=`, `>`, `>=`, `~`, `!~`, `IN (...)`, `NOT IN (...)`, `IS EMPTY`, `IS NOT EMPTY`, `IS NULL`, `IS NOT NULL`
- Logical combinators: `AND`, `OR`, `NOT`, nested parentheses `(...)`
- Functions and relative dates: `currentUser()`, `now()`, `startOfDay()`, `-7d`, `-24h`, `-2w`
- Ordering: multi-key `ORDER BY <field> [ASC|DESC], ...` with priority rank ordering and numeric issue-key suffix sorting
- Fields: `key`, `project`, `summary`, `description`, `text`, `type`/`issuetype`, `status`, `priority`, `assignee`, `reporter`, `sprint`, `labels`, `components`, `story_points`, `resolution`, `created`, `updated`

## Development and Testing

```bash
ruff format src tests
ruff check src tests
pytest -q
```

## License

MIT License. Copyright (c) 2026 Aman Hammad.
