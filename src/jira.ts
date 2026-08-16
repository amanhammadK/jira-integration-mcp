const BASE = process.env.JIRA_URL || "";
const EMAIL = process.env.JIRA_EMAIL || "";
const TOKEN = process.env.JIRA_API_TOKEN || "";

function buildAuth(): string {
  if (!BASE || !EMAIL || !TOKEN) {
    throw new Error("JIRA_URL, JIRA_EMAIL, and JIRA_API_TOKEN are required");
  }
  const credentials = Buffer.from(`${EMAIL}:${TOKEN}`).toString("base64");
  return `Basic ${credentials}`;
}

async function request<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  const response = await fetch(`${BASE}/rest/api/3${path}`, {
    method,
    headers: {
      Authorization: buildAuth(),
      "Content-Type": "application/json",
      Accept: "application/json",
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!response.ok) {
    const text = await response.text();
    throw new Error(`Jira API error ${response.status}: ${text}`);
  }
  return response.json();
}

// ─── Raw API types ───

interface RawIssue {
  id: string;
  key: string;
  fields: {
    summary: string;
    status?: { name: string };
    priority?: { name: string };
    assignee?: { displayName: string; accountId: string };
    issuetype?: { name: string };
    created: string;
    updated: string;
    description?: any;
    story_points?: number;
    customfield_10016?: number;
    labels?: string[];
    subtasks?: { key: string }[];
    issuelinks?: {
      type: { name: string; inward: string; outward: string };
      inwardIssue?: { key: string; fields: { status: { name: string } } };
      outwardIssue?: { key: string; fields: { status: { name: string } } };
    }[];
    statuscategorychangedate?: string;
  };
}

interface RawSearchResult {
  issues: RawIssue[];
  total: number;
  startAt: number;
  maxResults: number;
}

// ─── Shared API types ───

export interface Project {
  id: string;
  key: string;
  name: string;
  type: string;
}

export interface Issue {
  id: string;
  key: string;
  summary: string;
  status?: string;
  priority?: string;
  assignee?: string;
  description?: string;
  created?: string;
  updated?: string;
  issueType?: string;
  labels?: string[];
  storyPoints?: number;
}

function mapIssue(raw: RawIssue): Issue {
  const sp = raw.fields.customfield_10016 ?? raw.fields.story_points;
  return {
    id: raw.id,
    key: raw.key,
    summary: raw.fields.summary,
    status: raw.fields.status?.name,
    priority: raw.fields.priority?.name,
    assignee: raw.fields.assignee?.displayName,
    description: raw.fields.description,
    created: raw.fields.created,
    updated: raw.fields.updated,
    issueType: raw.fields.issuetype?.name,
    labels: raw.fields.labels,
    storyPoints: typeof sp === "number" ? sp : undefined,
  };
}

// ─── Base CRUD (kept for backward compat) ───

export async function listProjects(): Promise<Project[]> {
  const data = await request<RawIssue[]>("/project");
  return (data as any).map((p: any) => ({
    id: p.id,
    key: p.key,
    name: p.name,
    type: p.projectTypeKey,
  }));
}

export async function listIssues(
  projectKey?: string,
  jql?: string,
  maxResults = 25
): Promise<Issue[]> {
  const query = jql || (projectKey ? `project=${projectKey}` : "");
  const params = new URLSearchParams({ jql: query, maxResults: String(maxResults) });
  const data = await request<RawSearchResult>(`/search?${params}`);
  return data.issues.map(mapIssue);
}

export async function getIssue(issueKey: string): Promise<Issue | null> {
  try {
    const i = await request<RawIssue>(`/issue/${issueKey}`);
    return mapIssue(i);
  } catch {
    return null;
  }
}

export async function createIssue(
  projectKey: string,
  summary: string,
  description?: string,
  issueType = "Task",
  priority?: string
): Promise<{ id: string; key: string }> {
  const fields: any = {
    project: { key: projectKey },
    summary,
    issuetype: { name: issueType },
  };
  if (description) {
    fields.description = {
      type: "doc",
      version: 1,
      content: [{ type: "paragraph", content: [{ type: "text", text: description }] }],
    };
  }
  if (priority) fields.priority = { name: priority };
  const result = await request<{ id: string; key: string }>("/issue", "POST", { fields });
  return { id: result.id, key: result.key };
}

export async function transitionIssue(
  issueKey: string,
  transitionName: string
): Promise<{ key: string; status: string }> {
  const transitions = await request<{ transitions: { id: string; name: string }[] }>(
    `/issue/${issueKey}/transitions`
  );
  const match = transitions.transitions.find(
    (t) => t.name.toLowerCase() === transitionName.toLowerCase()
  );
  if (!match) {
    const available = transitions.transitions.map((t) => t.name).join(", ");
    throw new Error(`Transition "${transitionName}" not found. Available: ${available}`);
  }
  await request(`/issue/${issueKey}/transitions`, "POST", { transition: { id: match.id } });
  return { key: issueKey, status: transitionName };
}

// ─── Internal helpers ───

async function fetchAllProjectIssues(projectKey: string): Promise<RawIssue[]> {
  const issues: RawIssue[] = [];
  let startAt = 0;
  const pageSize = 100;
  while (true) {
    const params = new URLSearchParams({
      jql: `project=${projectKey} ORDER BY created DESC`,
      maxResults: String(pageSize),
      startAt: String(startAt),
    });
    const data = await request<RawSearchResult>(`/search?${params}`);
    issues.push(...data.issues);
    startAt += data.issues.length;
    if (startAt >= data.total || data.issues.length === 0) break;
  }
  return issues;
}

function daysSince(isoDate: string): number {
  const now = Date.now();
  const then = new Date(isoDate).getTime();
  return Math.floor((now - then) / (1000 * 60 * 60 * 24));
}

function parseStoryPoints(raw: RawIssue): number {
  const v = raw.fields.customfield_10016 ?? raw.fields.story_points;
  return typeof v === "number" ? v : 0;
}

// ─── Intelligent tools ───

// 1. smart_search — parse natural language into JQL and execute it
const KNOWN_PROJECTS: Record<string, string[]> = {};
const ISSUE_TYPES = ["bug", "story", "task", "epic", "sub-task", "subtask", "incident", "improvement"];
const PRIORITIES = ["highest", "high", "medium", "low", "lowest", "blocker", "critical", "major", "minor", "trivial"];

function escapeJqlValue(v: string): string {
  return v.replace(/"/g, '\\"');
}

export async function smartSearch(query: string): Promise<{ jql: string; results: Issue[]; explanation: string }> {
  const lower = query.toLowerCase();

  // Project extraction — look for capitalised words followed by "project" or just known keys
  const projectMatch = lower.match(/(?:in|project)\s+([A-Z][A-Za-z0-9]+)/g);
  let projectClause = "";
  if (projectMatch) {
    const last = projectMatch[projectMatch.length - 1];
    const proj = last.replace(/^(?:in|project)\s+/i, "").toUpperCase();
    projectClause = `project="${proj}"`;
  }

  // Assignee
  const assigneeMatch = lower.match(/(?:assigned?|assigned\s+to|by)\s+["']?([a-zA-Z\s]+?)["']?\s*(?:this|last|in|,|$)/);
  const assigneeClause = assigneeMatch
    ? `assignee="${escapeJqlValue(assigneeMatch[1].trim())}"`
    : "";

  // Date range
  let dateClause = "";
  const today = new Date();
  const fmt = (d: Date) => d.toISOString().split("T")[0];

  if (/this\s+week/.test(lower)) {
    const start = new Date(today);
    start.setDate(today.getDate() - today.getDay());
    dateClause = `created >= "${fmt(start)}"`;
  } else if (/last\s+week/.test(lower)) {
    const end = new Date(today);
    end.setDate(today.getDate() - today.getDay());
    const start = new Date(end);
    start.setDate(end.getDate() - 7);
    dateClause = `created >= "${fmt(start)}" AND created < "${fmt(end)}"`;
  } else if (/today/.test(lower)) {
    dateClause = `created >= "${fmt(today)}"`;
  } else if (/yesterday/.test(lower)) {
    const y = new Date(today);
    y.setDate(today.getDate() - 1);
    dateClause = `created >= "${fmt(y)}" AND created < "${fmt(today)}"`;
  } else if (/this\s+month/.test(lower)) {
    const start = new Date(today.getFullYear(), today.getMonth(), 1);
    dateClause = `created >= "${fmt(start)}"`;
  } else if (/last\s+(\d+)\s+days?/.test(lower)) {
    const m = lower.match(/last\s+(\d+)\s+days?/)!;
    const d = new Date(today);
    d.setDate(today.getDate() - parseInt(m[1]));
    dateClause = `created >= "${fmt(d)}"`;
  }

  // Issue type
  const typeMatch = ISSUE_TYPES.find((t) => lower.includes(t));
  const typeClause = typeMatch ? `issuetype="${typeMatch}"` : "";

  // Priority
  const prioMatch = PRIORITIES.find((p) => lower.includes(p));
  const prioClause = prioMatch ? `priority=${prioMatch}` : "";

  // Status keywords
  let statusClause = "";
  if (/\b(open|backlog)\b/.test(lower)) {
    statusClause = 'status="To Do"';
  } else if (/\bin\s+progress\b/.test(lower)) {
    statusClause = 'status="In Progress"';
  } else if (/\b(closed|done|resolved|finished)\b/.test(lower)) {
    statusClause = "statusCategory=Done";
  } else if (/\b(blocked|stuck)\b/.test(lower)) {
    statusClause = 'status="Blocked"';
  }

  // Text search — extract quoted strings or bare words that aren't keywords
  const textMatch = query.match(/["']([^"']+)["']/);
  const textClause = textMatch ? `summary ~ "${escapeJqlValue(textMatch[1])}"` : "";

  const clauses = [projectClause, assigneeClause, dateClause, typeClause, prioClause, statusClause, textClause].filter(Boolean);
  const jql = clauses.length > 0 ? clauses.join(" AND ") + " ORDER BY updated DESC" : `order by updated DESC`;

  const explanation = buildExplanation({ projectClause, assigneeClause, dateClause, typeClause, prioClause, statusClause, textClause });

  const data = await request<RawSearchResult>(
    `/search?${new URLSearchParams({ jql, maxResults: "25" })}`
  );

  return {
    jql,
    results: data.issues.map(mapIssue),
    explanation,
  };
}

function buildExplanation(parts: Record<string, string>): string {
  const map: [string, string][] = [
    ["projectClause", "Project filter"],
    ["assigneeClause", "Assignee filter"],
    ["dateClause", "Date range"],
    ["typeClause", "Issue type"],
    ["prioClause", "Priority"],
    ["statusClause", "Status"],
    ["textClause", "Text search"],
  ];
  const active = map.filter(([k]) => parts[k]).map(([, label]) => label);
  return `Parsed filters: ${active.join(", ")}`;
}

// 2. analyze_workload
export interface WorkloadAssignment {
  assignee: string;
  openIssues: number;
  totalStoryPoints: number;
  byStatus: Record<string, number>;
  byPriority: Record<string, number>;
  avgAgeDays: number;
}

export interface WorkloadAnalysis {
  projectKey: string;
  totalOpenIssues: number;
  assignments: WorkloadAssignment[];
  overloaded: string[];
  underutilized: string[];
  averagePoints: number;
  medianPoints: number;
  summary: string;
}

export async function analyzeWorkload(projectKey: string): Promise<WorkloadAnalysis> {
  const allIssues = await fetchAllProjectIssues(projectKey);
  const openIssues = allIssues.filter(
    (i) => i.fields.statuscategorychangedate === undefined || !isDone(i)
  );

  const byAssignee = new Map<string, RawIssue[]>();
  for (const issue of openIssues) {
    const name = issue.fields.assignee?.displayName || "Unassigned";
    if (!byAssignee.has(name)) byAssignee.set(name, []);
    byAssignee.get(name)!.push(issue);
  }

  const assignments: WorkloadAssignment[] = [];
  const pointsList: number[] = [];

  for (const [assignee, issues] of byAssignee) {
    const byStatus: Record<string, number> = {};
    const byPriority: Record<string, number> = {};
    let totalPoints = 0;
    let totalAge = 0;

    for (const issue of issues) {
      const status = issue.fields.status?.name || "Unknown";
      const priority = issue.fields.priority?.name || "None";
      byStatus[status] = (byStatus[status] || 0) + 1;
      byPriority[priority] = (byPriority[priority] || 0) + 1;
      const sp = parseStoryPoints(issue);
      totalPoints += sp;
      totalAge += daysSince(issue.fields.created);
    }

    pointsList.push(totalPoints);
    assignments.push({
      assignee,
      openIssues: issues.length,
      totalStoryPoints: totalPoints,
      byStatus,
      byPriority,
      avgAgeDays: issues.length > 0 ? Math.round(totalAge / issues.length) : 0,
    });
  }

  assignments.sort((a, b) => b.totalStoryPoints - a.totalStoryPoints);

  const avgPoints = assignments.length > 0
    ? pointsList.reduce((a, b) => a + b, 0) / assignments.length
    : 0;
  const sorted = [...pointsList].sort((a, b) => a - b);
  const medianPoints = sorted.length > 0
    ? sorted.length % 2 === 0
      ? (sorted[sorted.length / 2 - 1] + sorted[sorted.length / 2]) / 2
      : sorted[Math.floor(sorted.length / 2)]
    : 0;

  const highThreshold = avgPoints * 1.5;
  const lowThreshold = avgPoints * 0.4;

  const overloaded = assignments
    .filter((a) => a.totalStoryPoints > highThreshold && a.openIssues > 0)
    .map((a) => a.assignee);

  const underutilized = assignments
    .filter((a) => a.totalStoryPoints < lowThreshold && a.assignee !== "Unassigned")
    .map((a) => a.assignee);

  const summary = `Project ${projectKey}: ${openIssues.length} open issues across ${assignments.length} people. ` +
    `Avg ${avgPoints.toFixed(1)} pts/person. ` +
    (overloaded.length > 0 ? `Overloaded: ${overloaded.join(", ")}. ` : "") +
    (underutilized.length > 0 ? `Underutilized: ${underutilized.join(", ")}. ` : "");

  return {
    projectKey,
    totalOpenIssues: openIssues.length,
    assignments,
    overloaded,
    underutilized,
    averagePoints: Math.round(avgPoints * 10) / 10,
    medianPoints,
    summary,
  };
}

function isDone(issue: RawIssue): boolean {
  const cat = issue.fields.statuscategorychangedate;
  if (cat) {
    const sc = issue.fields.status?.name;
    if (sc === "Done" || sc === "Closed" || sc === "Resolved") return true;
  }
  const name = issue.fields.status?.name?.toLowerCase() || "";
  return name === "done" || name === "closed" || name === "resolved";
}

// 3. suggest_sprint
export interface SprintSuggestion {
  projectKey: string;
  requestedVelocity: number;
  selectedIssues: Issue[];
  totalPoints: number;
  totalIssues: number;
  rationale: string[];
  excludedHighPriority: Issue[];
  summary: string;
}

export async function suggestSprint(
  projectKey: string,
  velocity: number
): Promise<SprintSuggestion> {
  const allIssues = await fetchAllProjectIssues(projectKey);

  // Only consider open, non-done issues
  const candidates = allIssues.filter((i) => {
    const status = i.fields.status?.name?.toLowerCase() || "";
    return status !== "done" && status !== "closed" && status !== "resolved";
  });

  // Enrich with story points (default 1 if missing, but flag it)
  const scored = candidates.map((issue) => {
    const sp = parseStoryPoints(issue);
    const priorityWeight = priorityRank(issue.fields.priority?.name);
    return {
      raw: issue,
      issue: mapIssue(issue),
      points: sp || 1,
      hasPoints: sp > 0,
      priorityWeight,
      dependencyCount: (issue.fields.issuelinks || []).filter(
        (l) => l.inwardIssue || l.outwardIssue
      ).length,
    };
  });

  // Sort by: priority DESC, then dependency count ASC (prefer independent), then points DESC
  scored.sort((a, b) => {
    if (b.priorityWeight !== a.priorityWeight) return b.priorityWeight - a.priorityWeight;
    if (a.dependencyCount !== b.dependencyCount) return a.dependencyCount - b.dependencyCount;
    return b.points - a.points;
  });

  const selected: typeof scored = [];
  const rationale: string[] = [];
  let remaining = velocity;
  const excludedHighPriority: Issue[] = [];

  for (const item of scored) {
    if (item.points <= remaining) {
      selected.push(item);
      remaining -= item.points;
    } else if (item.priorityWeight >= 3 && item.points > remaining) {
      // High priority but doesn't fit — flag it
      excludedHighPriority.push(item.issue);
    }
  }

  const totalPoints = selected.reduce((s, i) => s + i.points, 0);
  const unpointed = selected.filter((i) => !i.hasPoints);

  if (unpointed.length > 0) {
    rationale.push(`${unpointed.length} issues lack story point estimates — consider estimating before sprint planning`);
  }
  if (excludedHighPriority.length > 0) {
    rationale.push(
      `${excludedHighPriority.length} high-priority issues (${excludedHighPriority.map((i) => i.key).join(", ")}) don't fit the remaining capacity`
    );
  }
  if (totalPoints < velocity * 0.7) {
    rationale.push(`Selected points (${totalPoints}) are below 70% of velocity (${velocity}) — consider pulling in more work`);
  }
  if (totalPoints > velocity * 1.1) {
    rationale.push(`Selected points (${totalPoints}) exceed velocity (${velocity}) by >10% — risk of overcommitting`);
  }
  rationale.push(`Capacity utilization: ${((totalPoints / velocity) * 100).toFixed(0)}%`);

  return {
    projectKey,
    requestedVelocity: velocity,
    selectedIssues: selected.map((s) => s.issue),
    totalPoints,
    totalIssues: selected.length,
    rationale,
    excludedHighPriority,
    summary:
      `Suggested ${selected.length} issues (${totalPoints} pts) for velocity ${velocity}. ` +
      rationale.join(" "),
  };
}

function priorityRank(name?: string): number {
  const map: Record<string, number> = {
    highest: 5,
    blocker: 5,
    critical: 5,
    high: 4,
    major: 4,
    medium: 3,
    minor: 2,
    low: 2,
    lowest: 1,
    trivial: 1,
  };
  return map[(name || "").toLowerCase()] ?? 3;
}

// 4. detect_bottlenecks
export interface BottleneckIssue {
  key: string;
  summary: string;
  status: string;
  daysInStatus: number;
  blockedBy: string[];
  blocks: string[];
  circularDeps: string[];
}

export interface BottleneckAnalysis {
  projectKey: string;
  staleIssues: BottleneckIssue[];
  blockedIssues: BottleneckIssue[];
  circularDependencyChains: string[][];
  summary: string;
}

export async function detectBottlenecks(projectKey: string): Promise<BottleneckAnalysis> {
  const allIssues = await fetchAllProjectIssues(projectKey);

  const openIssues = allIssues.filter((i) => {
    const s = i.fields.status?.name?.toLowerCase() || "";
    return s !== "done" && s !== "closed" && s !== "resolved";
  });

  // Status duration tracking
  const staleThreshold = 7;
  const staleIssues: BottleneckIssue[] = [];
  const issueMap = new Map<string, RawIssue>();
  for (const issue of openIssues) {
    issueMap.set(issue.key, issue);
  }

  // Build dependency graph
  const blocksMap = new Map<string, string[]>(); // key -> keys it blocks
  const blockedByMap = new Map<string, string[]>(); // key -> keys blocking it

  for (const issue of openIssues) {
    const links = issue.fields.issuelinks || [];
    for (const link of links) {
      if (link.outwardIssue) {
        const blocker = issue.key;
        const blocked = link.outwardIssue.key;
        if (!blocksMap.has(blocker)) blocksMap.set(blocker, []);
        blocksMap.get(blocker)!.push(blocked);
        if (!blockedByMap.has(blocked)) blockedByMap.set(blocked, []);
        blockedByMap.get(blocked)!.push(blocker);
      }
      if (link.inwardIssue) {
        const blocked = issue.key;
        const blocker = link.inwardIssue.key;
        if (!blocksMap.has(blocker)) blocksMap.set(blocker, []);
        blocksMap.get(blocker)!.push(blocked);
        if (!blockedByMap.has(blocked)) blockedByMap.set(blocked, []);
        blockedByMap.get(blocked)!.push(blocker);
      }
    }
  }

  // Detect stale issues
  for (const issue of openIssues) {
    const updated = issue.fields.updated;
    const age = daysSince(updated);
    if (age >= staleThreshold) {
      staleIssues.push({
        key: issue.key,
        summary: issue.fields.summary,
        status: issue.fields.status?.name || "Unknown",
        daysInStatus: age,
        blockedBy: blockedByMap.get(issue.key) || [],
        blocks: blocksMap.get(issue.key) || [],
        circularDeps: [],
      });
    }
  }
  staleIssues.sort((a, b) => b.daysInStatus - a.daysInStatus);

  // Detect blocked issues
  const blockedIssues: BottleneckIssue[] = [];
  for (const [key, blockers] of blockedByMap) {
    const issue = issueMap.get(key);
    if (issue) {
      blockedIssues.push({
        key,
        summary: issue.fields.summary,
        status: issue.fields.status?.name || "Unknown",
        daysInStatus: daysSince(issue.fields.updated),
        blockedBy: blockers,
        blocks: blocksMap.get(key) || [],
        circularDeps: [],
      });
    }
  }

  // Circular dependency detection using DFS
  const circularChains: string[][] = [];
  const visited = new Set<string>();
  const stack = new Set<string>();

  function dfs(node: string, path: string[]): void {
    if (stack.has(node)) {
      const cycleStart = path.indexOf(node);
      if (cycleStart >= 0) {
        circularChains.push([...path.slice(cycleStart), node]);
      }
      return;
    }
    if (visited.has(node)) return;

    visited.add(node);
    stack.add(node);
    path.push(node);

    for (const neighbor of blocksMap.get(node) || []) {
      dfs(neighbor, [...path]);
    }

    stack.delete(node);
  }

  for (const key of issueMap.keys()) {
    dfs(key, []);
  }

  // Attach circular dep info to blocked issues
  for (const chain of circularChains) {
    for (const key of chain) {
      const bi = blockedIssues.find((b) => b.key === key);
      if (bi) {
        bi.circularDeps.push(chain.join(" → "));
      }
    }
  }

  const summary =
    `Project ${projectKey}: ` +
    `${staleIssues.length} stale issues (>${staleThreshold} days), ` +
    `${blockedIssues.length} blocked issues, ` +
    `${circularChains.length} circular dependency chains.`;

  return {
    projectKey,
    staleIssues,
    blockedIssues,
    circularDependencyChains: circularChains,
    summary,
  };
}

// 5. generate_standup
export interface StandupReport {
  assignee: string;
  workedOnYesterday: Issue[];
  inProgress: Issue[];
  blocked: Issue[];
  recentlyDone: Issue[];
  upcomingDeadlines: Issue[];
  generatedAt: string;
  summary: string;
}

export async function generateStandup(assignee: string): Promise<StandupReport> {
  const today = new Date();
  const fmt = (d: Date) => d.toISOString().split("T")[0];
  const yesterday = new Date(today);
  yesterday.setDate(today.getDate() - 1);
  const threeDaysAgo = new Date(today);
  threeDaysAgo.setDate(today.getDate() - 3);

  // Fetch issues worked on in last 3 days (JQL can't filter by assignee changes, so we fetch recent and filter)
  const jqlRecent = `assignee="${assignee}" AND updated >= "${fmt(threeDaysAgo)}" ORDER BY updated DESC`;
  const recentData = await request<RawSearchResult>(
    `/search?${new URLSearchParams({ jql: jqlRecent, maxResults: "50" })}`
  );

  const workedOnYesterday: Issue[] = [];
  const recentlyDone: Issue[] = [];

  for (const issue of recentData.issues) {
    const updated = new Date(issue.fields.updated);
    const status = issue.fields.status?.name?.toLowerCase() || "";
    const isDoneStatus = status === "done" || status === "closed" || status === "resolved";

    if (updated >= yesterday && !isDoneStatus) {
      workedOnYesterday.push(mapIssue(issue));
    }
    if (isDoneStatus && daysSince(issue.fields.updated) <= 3) {
      recentlyDone.push(mapIssue(issue));
    }
  }

  // In progress
  const jqlInProgress = `assignee="${assignee}" AND status="In Progress" ORDER BY updated DESC`;
  const inProgressData = await request<RawSearchResult>(
    `/search?${new URLSearchParams({ jql: jqlInProgress, maxResults: "20" })}`
  );
  const inProgress = inProgressData.issues.map(mapIssue);

  // Blocked
  const jqlBlocked = `assignee="${assignee}" AND status="Blocked" ORDER BY updated DESC`;
  const blockedData = await request<RawSearchResult>(
    `/search?${new URLSearchParams({ jql: jqlBlocked, maxResults: "20" })}`
  );
  const blocked = blockedData.issues.map(mapIssue);

  const summary = [
    `Standup for ${assignee} (${fmt(today)}):`,
    workedOnYesterday.length > 0
      ? `Yesterday: ${workedOnYesterday.map((i) => `${i.key} (${i.status})`).join(", ")}`
      : "Yesterday: No updates found",
    inProgress.length > 0
      ? `In Progress: ${inProgress.map((i) => `${i.key} — ${i.summary}`).join(", ")}`
      : "In Progress: None",
    blocked.length > 0
      ? `BLOCKED: ${blocked.map((i) => `${i.key} — ${i.summary}`).join(", ")}`
      : "Blocked: None",
    recentlyDone.length > 0
      ? `Recently Done: ${recentlyDone.map((i) => i.key).join(", ")}`
      : "",
  ]
    .filter(Boolean)
    .join("\n");

  return {
    assignee,
    workedOnYesterday,
    inProgress,
    blocked,
    recentlyDone,
    upcomingDeadlines: [],
    generatedAt: today.toISOString(),
    summary,
  };
}
