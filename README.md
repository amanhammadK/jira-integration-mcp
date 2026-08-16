# Jira Integration MCP

MCP server for [Jira](https://www.atlassian.com/software/jira) with smart NL-to-JQL search, workload analysis, sprint planning, bottleneck detection, and standup generation.

## Features

- **10 tools** — list_projects, list_issues, get_issue, create_issue, transition_issue, smart_search, analyze_workload, suggest_sprint, detect_bottlenecks, generate_standup
- **Smart Search** — parse natural language like "urgent bugs in PROJ this week" into JQL
- **Workload Analysis** — per-person breakdown with overload detection
- **Sprint Planning** — velocity-based issue selection with capacity warnings
- **Bottleneck Detection** — stale issues, blocked issues, circular dependencies
- **Standup Generation** — daily standup reports from Jira data

## Install

```bash
npm install
npm run build
```

## Configure

```bash
cp .env.example .env
# Add your Jira credentials
```

## Usage

### With Claude Desktop

Add to your `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "jira": {
      "command": "node",
      "args": ["/path/to/jira-integration-mcp/dist/index.js"],
      "env": {
        "JIRA_URL": "https://your-domain.atlassian.net",
        "JIRA_EMAIL": "your-email@example.com",
        "JIRA_API_TOKEN": "your-api-token"
      }
    }
  }
}
```

## Tools

| Tool | Description |
|------|-------------|
| `list_projects` | List all Jira projects |
| `list_issues` | Search issues by project or JQL |
| `get_issue` | Get a specific issue by key |
| `create_issue` | Create a new issue |
| `transition_issue` | Move an issue to a different status |
| `smart_search` | Natural language search with JQL generation |
| `analyze_workload` | Per-person workload breakdown |
| `suggest_sprint` | Velocity-based sprint planning |
| `detect_bottlenecks` | Find stale/blocked issues and circular deps |
| `generate_standup` | Daily standup report for a person |

## License

MIT
