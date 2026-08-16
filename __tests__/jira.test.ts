// @ts-nocheck
// Mock fetch globally
const mockFetch = jest.fn();
global.fetch = mockFetch;

// Set env vars before import
process.env.JIRA_URL = "https://test.atlassian.net";
process.env.JIRA_EMAIL = "test@example.com";
process.env.JIRA_API_TOKEN = "test-token";

import { smartSearch, analyzeWorkload, suggestSprint, detectBottlenecks, generateStandup } from "../src/jira.js";

describe("jira-integration-mcp", () => {
  beforeEach(() => {
    mockFetch.mockReset();
  });

  function mockJiraResponse(data: any) {
    mockFetch.mockResolvedValue({
      ok: true,
      json: () => Promise.resolve(data),
    });
  }

  test("smartSearch parses issue type", async () => {
    mockJiraResponse({ issues: [], total: 0, startAt: 0, maxResults: 25 });
    const result = await smartSearch("bugs in project");
    expect(result.jql).toContain('issuetype="bug"');
  });

  test("analyzeWorkload returns assignments", async () => {
    mockJiraResponse({
      issues: [
        { id: "1", key: "PROJ-1", fields: { summary: "Task 1", status: { name: "To Do" }, assignee: { displayName: "Alice" }, created: "2026-01-01", updated: "2026-01-10" } },
        { id: "2", key: "PROJ-2", fields: { summary: "Task 2", status: { name: "In Progress" }, assignee: { displayName: "Alice" }, created: "2026-01-01", updated: "2026-01-10" } },
      ],
      total: 2,
      startAt: 0,
      maxResults: 100,
    });
    const result = await analyzeWorkload("PROJ");
    expect(result.projectKey).toBe("PROJ");
    expect(result.assignments.length).toBeGreaterThan(0);
  });

  test("generateStandup returns report", async () => {
    mockJiraResponse({ issues: [], total: 0, startAt: 0, maxResults: 50 });
    const result = await generateStandup("alice");
    expect(result.assignee).toBe("alice");
    expect(result.generatedAt).toBeDefined();
  });
});
