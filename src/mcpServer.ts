// @ts-nocheck
import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import {
  listProjects,
  listIssues,
  getIssue,
  createIssue,
  transitionIssue,
  smartSearch,
  analyzeWorkload,
  suggestSprint,
  detectBottlenecks,
  generateStandup,
} from "./jira.js";

export const server = new Server(
  { name: "jira-integration-mcp", version: "2.0.0" },
  { capabilities: { tools: {} } }
);

server.setRequestHandler("list_tools", async () => ({
  tools: [
    // ─── Legacy tools ───
    {
      name: "list_projects",
      description: "List all Jira projects",
      inputSchema: { type: "object", properties: {} },
    },
    {
      name: "list_issues",
      description: "Search Jira issues by project or JQL",
      inputSchema: {
        type: "object",
        properties: {
          projectKey: { type: "string", description: "Project key (e.g. PROJ)" },
          jql: { type: "string", description: "JQL query string" },
          maxResults: { type: "number", description: "Max results (default 25)" },
        },
      },
    },
    {
      name: "get_issue",
      description: "Get a Jira issue by key",
      inputSchema: {
        type: "object",
        properties: {
          issueKey: { type: "string", description: "Issue key (e.g. PROJ-123)" },
        },
        required: ["issueKey"],
      },
    },
    {
      name: "create_issue",
      description: "Create a new Jira issue",
      inputSchema: {
        type: "object",
        properties: {
          projectKey: { type: "string" },
          summary: { type: "string" },
          description: { type: "string" },
          issueType: { type: "string", default: "Task" },
          priority: { type: "string" },
        },
        required: ["projectKey", "summary"],
      },
    },
    {
      name: "transition_issue",
      description: "Transition a Jira issue to a new status",
      inputSchema: {
        type: "object",
        properties: {
          issueKey: { type: "string" },
          transitionName: { type: "string", description: "e.g. Done, In Progress" },
        },
        required: ["issueKey", "transitionName"],
      },
    },
    // ─── Intelligent tools ───
    {
      name: "smart_search",
      description:
        'Parse natural language into JQL and search. Supports queries like "bugs assigned to me this week in Payment project", "high priority blockers last 7 days", "stories in PROJ done yesterday"',
      inputSchema: {
        type: "object",
        properties: {
          query: {
            type: "string",
            description: 'Natural language query (e.g. "bugs assigned to me this week in PROJ")',
          },
        },
        required: ["query"],
      },
    },
    {
      name: "analyze_workload",
      description:
        "Analyze team workload distribution: story points per person, overloaded/underutilized detection, work status breakdown",
      inputSchema: {
        type: "object",
        properties: {
          projectKey: {
            type: "string",
            description: "Project key to analyze (e.g. PROJ)",
          },
        },
        required: ["projectKey"],
      },
    },
    {
      name: "suggest_sprint",
      description:
        "Suggest which issues to include in the next sprint based on priority, dependencies, effort estimates, and team velocity",
      inputSchema: {
        type: "object",
        properties: {
          projectKey: {
            type: "string",
            description: "Project key (e.g. PROJ)",
          },
          velocity: {
            type: "number",
            description: "Team velocity in story points for the sprint",
          },
        },
        required: ["projectKey", "velocity"],
      },
    },
    {
      name: "detect_bottlenecks",
      description:
        "Find stale issues (>7 days in same status), blocked issues, and circular dependency chains in a project",
      inputSchema: {
        type: "object",
        properties: {
          projectKey: {
            type: "string",
            description: "Project key to analyze (e.g. PROJ)",
          },
        },
        required: ["projectKey"],
      },
    },
    {
      name: "generate_standup",
      description:
        "Generate a standup report for a team member: what they worked on yesterday, current progress, blockers, and recent completions",
      inputSchema: {
        type: "object",
        properties: {
          assignee: {
            type: "string",
            description: "Assignee display name or account ID",
          },
        },
        required: ["assignee"],
      },
    },
  ],
}));

server.setRequestHandler("call_tool", async (request) => {
  const { name, arguments: args } = request.params;
  switch (name) {
    case "list_projects":
      return { content: [{ type: "text", text: JSON.stringify(await listProjects(), null, 2) }] };
    case "list_issues":
      return {
        content: [
          {
            type: "text",
            text: JSON.stringify(
              await listIssues(args.projectKey, args.jql, args.maxResults),
              null,
              2
            ),
          },
        ],
      };
    case "get_issue":
      return {
        content: [{ type: "text", text: JSON.stringify(await getIssue(args.issueKey), null, 2) }],
      };
    case "create_issue":
      return {
        content: [
          {
            type: "text",
            text: JSON.stringify(
              await createIssue(
                args.projectKey,
                args.summary,
                args.description,
                args.issueType,
                args.priority
              ),
              null,
              2
            ),
          },
        ],
      };
    case "transition_issue":
      return {
        content: [
          {
            type: "text",
            text: JSON.stringify(
              await transitionIssue(args.issueKey, args.transitionName),
              null,
              2
            ),
          },
        ],
      };
    // ─── Intelligent tools ───
    case "smart_search":
      return {
        content: [
          {
            type: "text",
            text: JSON.stringify(await smartSearch(args.query), null, 2),
          },
        ],
      };
    case "analyze_workload":
      return {
        content: [
          {
            type: "text",
            text: JSON.stringify(await analyzeWorkload(args.projectKey), null, 2),
          },
        ],
      };
    case "suggest_sprint":
      return {
        content: [
          {
            type: "text",
            text: JSON.stringify(
              await suggestSprint(args.projectKey, args.velocity),
              null,
              2
            ),
          },
        ],
      };
    case "detect_bottlenecks":
      return {
        content: [
          {
            type: "text",
            text: JSON.stringify(await detectBottlenecks(args.projectKey), null, 2),
          },
        ],
      };
    case "generate_standup":
      return {
        content: [
          {
            type: "text",
            text: JSON.stringify(await generateStandup(args.assignee), null, 2),
          },
        ],
      };
    default:
      throw new Error("Unknown tool");
  }
});
