# Jira Integration MCP

[![MCP](https://img.shields.io/badge/MCP-Compatible-blue)](https://modelcontextprotocol.io)
[![TypeScript](https://img.shields.io/badge/TypeScript-5.6-blue)](https://www.typescriptlang.org)
[![Jira API](https://img.shields.io/badge/Jira%20API-v3-blue)](https://developer.atlassian.com/cloud/jira/platform/rest/v3/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](./LICENSE)

MCP server for Jira — smart NL-to-JQL search, workload analysis, sprint planning, bottleneck detection, and standup generation.

## Features

- **Smart Search** — Parse natural language queries into JQL (e.g., "bugs assigned to me this week in Payment project")
- **Workload Analysis** — Analyze team workload distribution with overloaded/underutilized detection
- **Sprint Planning** — AI-powered sprint suggestions based on priority, dependencies, and velocity
- **Bottleneck Detection** — Find stale issues, blocked tasks, and circular dependency chains
- **Standup Generation** — Auto-generate standup reports from Jira activity
- **Full CRUD** — Create, read, update, and transition Jira issues

## Tools

| Tool | Description |
|------|-------------|
| `list_projects` | List all Jira projects |
| `list_issues` | Search issues by project or JQL |
| `get_issue` | Get a specific issue by key |
| `create_issue` | Create a new issue |
| `transition_issue` | Move an issue to a new status |
| `smart_search` | Natural language search converted to JQL |
| `analyze_workload` | Team workload distribution analysis |
| `suggest_sprint` | AI sprint planning suggestions |
| `detect_bottlenecks` | Find stale and blocked issues |
| `generate_standup` | Generate standup reports |

## Installation

```bash
npm install jira-integration-mcp
```

### From Source

```bash
git clone https://github.com/your-org/jira-integration-mcp.git
cd jira-integration-mcp
npm install
npm run build
```

## Usage

### MCP Server Configuration

```json
{
  "mcpServers": {
    "jira": {
      "command": "node",
      "args": ["path/to/jira-integration-mcp/dist/index.js"],
      "env": {
        "JIRA_URL": "https://your-domain.atlassian.net",
        "JIRA_EMAIL": "your-email@example.com",
        "JIRA_API_TOKEN": "your-api-token"
      }
    }
  }
}
```

### Smart Search (Natural Language)

```typescript
const result = await client.callTool({
  name: "smart_search",
  arguments: {
    query: "high priority bugs in PROJ assigned to John last 7 days"
  }
});

// Returns:
// {
//   "jql": "project=\"PROJ\" AND assignee=\"John\" AND created >= \"2024-01-08\" AND issuetype=\"bug\" AND priority=high ORDER BY updated DESC",
//   "results": [...],
//   "analysis": { "complexity": "medium", "filters": [...] }
// }
```

### Analyze Team Workload

```typescript
const result = await client.callTool({
  name: "analyze_workload",
  arguments: { projectKey: "PROJ" }
});

// Returns per-person story points, overloaded/underutilized detection
```

### Sprint Planning

```typescript
const result = await client.callTool({
  name: "suggest_sprint",
  arguments: {
    projectKey: "PROJ",
    velocity: 40
  }
});

// Returns prioritized issue list with capacity analysis
```

### Detect Bottlenecks

```typescript
const result = await client.callTool({
  name: "detect_bottlenecks",
  arguments: { projectKey: "PROJ" }
});

// Returns stale issues, blocked tasks, circular dependencies
```

### Generate Standup

```typescript
const result = await client.callTool({
  name: "generate_standup",
  arguments: { assignee: "John Smith" }
});

// Returns yesterday's work, current tasks, blockers, recent completions
```

## Smart Search Capabilities

The natural language parser understands:

| Intent | Example | JQL Generated |
|--------|---------|---------------|
| Project filter | "in PROJ" | `project="PROJ"` |
| Assignee | "assigned to John" | `assignee="John"` |
| Date ranges | "this week", "last 7 days" | `created >= "2024-01-08"` |
| Issue types | "bugs", "stories", "tasks" | `issuetype="bug"` |
| Priorities | "high priority", "blockers" | `priority=high` |
| Status | "in progress", "blocked" | `status="In Progress"` |
| Text search | `"login error"` | `summary ~ "login error"` |

## Architecture

```
┌─────────────────────────────────────────────┐
│             MCP Client (IDE/Agent)          │
└──────────────────┬──────────────────────────┘
                   │
                   ▼
┌─────────────────────────────────────────────┐
│         Jira Integration MCP Server         │
│  ┌─────────────┐  ┌──────────────────────┐  │
│  │ Smart Search │  │ Workload Analyzer    │  │
│  │ NL → JQL     │  │ • Story points       │  │
│  └──────┬──────┘  │ • Overloaded detect  │  │
│         │         └──────────┬───────────┘  │
│  ┌──────┴──────┐  ┌─────────┴──────────┐   │
│  │   Sprint    │  │  Bottleneck         │   │
│  │  Planner    │  │  Detector           │   │
│  └──────┬──────┘  └─────────┬──────────┘   │
│         │                   │              │
│         ▼                   ▼              │
│  ┌──────────────────────────────────────┐   │
│  │        Jira REST API v3              │   │
│  │  • Basic Auth (email + token)        │   │
│  │  • Full CRUD operations              │   │
│  │  • JQL query execution               │   │
│  └──────────────────────────────────────┘   │
└─────────────────────────────────────────────┘
```

## Sprint Planning Algorithm

1. **Fetch all open issues** in the project
2. **Score each issue** by:
   - Priority weight (blocker=5, critical=5, high=4, medium=3, low=2)
   - Dependency count (prefer independent issues)
   - Story points (default to 1 if unestimated)
3. **Sort** by priority DESC, dependencies ASC, points DESC
4. **Select issues** greedily until velocity capacity is reached
5. **Flag concerns**:
   - Issues lacking story point estimates
   - High-priority issues that don't fit capacity
   - Over/under-utilization warnings

## Bottleneck Detection

### Stale Issues
Issues with no activity for more than 7 days (configurable).

### Blocked Issues
Issues with inbound "blocks" links from other issues.

### Circular Dependencies
DFS-based cycle detection in the dependency graph. Returns full chain: `A → B → C → A`.

## Environment Variables

| Variable | Description | Required |
|----------|-------------|----------|
| `JIRA_URL` | Jira instance URL (e.g., `https://domain.atlassian.net`) | Yes |
| `JIRA_EMAIL` | Jira account email | Yes |
| `JIRA_API_TOKEN` | Jira API token | Yes |

### Generating a Jira API Token

1. Go to https://id.atlassian.com/manage-profile/security/api-tokens
2. Click "Create API token"
3. Copy the token and store it securely

## Workload Analysis Output

```json
{
  "projectKey": "PROJ",
  "totalOpenIssues": 47,
  "assignments": [
    {
      "assignee": "Alice Chen",
      "openIssues": 12,
      "totalStoryPoints": 34,
      "byStatus": { "In Progress": 5, "To Do": 7 },
      "byPriority": { "High": 3, "Medium": 8, "Low": 1 },
      "avgAgeDays": 14
    }
  ],
  "overloaded": ["Alice Chen"],
  "underutilized": ["Bob Smith"],
  "averagePoints": 18.5,
  "medianPoints": 16,
  "summary": "Project PROJ: 47 open issues across 3 people. Avg 18.5 pts/person. Overloaded: Alice Chen. Underutilized: Bob Smith."
}
```

## Testing

```bash
npm test
```

## License

MIT
