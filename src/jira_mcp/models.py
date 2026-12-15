"""Data models for Jira issues, sprints, transitions, and workflow rules."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

PRIORITY_RANK: dict[str, int] = {
    "lowest": 1,
    "trivial": 1,
    "low": 2,
    "minor": 2,
    "medium": 3,
    "normal": 3,
    "high": 4,
    "major": 4,
    "highest": 5,
    "critical": 5,
    "blocker": 6,
}

DEFAULT_WORKFLOW: dict[str, list[str]] = {
    "To Do": ["In Progress", "Blocked", "Won't Do"],
    "Open": ["In Progress", "Blocked", "Closed"],
    "In Progress": ["In Review", "Blocked", "To Do", "Done"],
    "In Review": ["Done", "In Progress", "Blocked"],
    "Blocked": ["In Progress", "To Do"],
    "Done": ["In Progress", "Reopened"],
    "Closed": ["Reopened", "In Progress"],
    "Reopened": ["In Progress", "Blocked", "Done"],
    "Won't Do": ["To Do"],
}

HIGH_PRIORITIES: frozenset[str] = frozenset({"high", "highest", "critical", "blocker", "major"})
ACTIVE_STATUSES: frozenset[str] = frozenset({"in progress", "in review", "blocked"})
DONE_STATUSES: frozenset[str] = frozenset({"done", "closed", "resolved", "won't do"})


def _extract_adf_text(node: Any) -> str:
    """Extract plain text from Jira Cloud Atlassian Document Format (ADF) payloads."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(_extract_adf_text(item) for item in node)
    if isinstance(node, dict):
        parts: list[str] = []
        if "text" in node and isinstance(node["text"], str):
            parts.append(node["text"])
        if "content" in node and isinstance(node["content"], list):
            parts.append(_extract_adf_text(node["content"]))
        node_type = node.get("type")
        if node_type in {"paragraph", "heading", "listItem"}:
            return "".join(parts) + "\n"
        return "".join(parts)
    return ""


@dataclass
class Sprint:
    """Represents a Jira sprint."""

    id: str
    name: str
    state: str = "active"
    start_date: str | None = None
    end_date: str | None = None
    goal: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "state": self.state,
            "start_date": self.start_date,
            "end_date": self.end_date,
            "goal": self.goal,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Sprint:
        return cls(
            id=str(data.get("id", "")),
            name=str(data.get("name", "")),
            state=str(data.get("state", "active")),
            start_date=data.get("start_date"),
            end_date=data.get("end_date"),
            goal=str(data.get("goal", "")),
        )


@dataclass
class Issue:
    """Normalized Jira issue record shared across local and live backends."""

    key: str
    project: str
    summary: str
    status: str
    priority: str = "Medium"
    issue_type: str = "Task"
    assignee: str | None = None
    reporter: str | None = None
    description: str = ""
    sprint: str | None = None
    labels: list[str] = field(default_factory=list)
    components: list[str] = field(default_factory=list)
    story_points: float | None = None
    resolution: str | None = None
    created: str = ""
    updated: str = ""
    added_to_sprint_at: str | None = None
    status_changed_at: str | None = None
    comments: list[dict[str, str]] = field(default_factory=list)
    transitions: list[str] | None = None

    def available_transitions(self) -> list[str]:
        """Return valid target statuses from the current issue state."""
        if self.transitions is not None:
            return list(self.transitions)
        for status_name, targets in DEFAULT_WORKFLOW.items():
            if status_name.lower() == self.status.lower():
                return list(targets)
        return ["To Do", "In Progress", "In Review", "Blocked", "Done"]

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "key": self.key,
            "project": self.project,
            "summary": self.summary,
            "description": self.description,
            "issue_type": self.issue_type,
            "status": self.status,
            "priority": self.priority,
            "assignee": self.assignee,
            "reporter": self.reporter,
            "sprint": self.sprint,
            "labels": list(self.labels),
            "components": list(self.components),
            "story_points": self.story_points,
            "resolution": self.resolution,
            "created": self.created,
            "updated": self.updated,
            "added_to_sprint_at": self.added_to_sprint_at,
            "status_changed_at": self.status_changed_at,
            "comments": list(self.comments),
        }
        if self.transitions is not None:
            payload["transitions"] = list(self.transitions)
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Issue:
        key = str(data["key"])
        project = str(data.get("project") or (key.split("-", 1)[0] if "-" in key else ""))
        story_points_raw = data.get("story_points")
        story_points = float(story_points_raw) if story_points_raw is not None else None
        transitions_raw = data.get("transitions")
        transitions = [str(t) for t in transitions_raw] if transitions_raw is not None else None
        return cls(
            key=key,
            project=project,
            summary=str(data.get("summary", "")),
            description=str(data.get("description", "")),
            issue_type=str(data.get("issue_type", data.get("type", "Task"))),
            status=str(data.get("status", "To Do")),
            priority=str(data.get("priority", "Medium")),
            assignee=data.get("assignee") or None,
            reporter=data.get("reporter") or None,
            sprint=data.get("sprint") or None,
            labels=[str(x) for x in (data.get("labels") or [])],
            components=[str(x) for x in (data.get("components") or [])],
            story_points=story_points,
            resolution=data.get("resolution") or None,
            created=str(data.get("created", "")),
            updated=str(data.get("updated", "")),
            added_to_sprint_at=data.get("added_to_sprint_at") or None,
            status_changed_at=data.get("status_changed_at") or None,
            comments=[dict(c) for c in (data.get("comments") or [])],
            transitions=transitions,
        )

    @classmethod
    def from_jira_api_v3(cls, raw: dict[str, Any]) -> Issue:
        """Convert a Jira Cloud REST API v3 issue JSON object into an Issue."""
        fields = raw.get("fields") or {}
        key = str(raw.get("key", ""))
        project_obj = fields.get("project") or {}
        project = str(project_obj.get("key") or (key.split("-", 1)[0] if "-" in key else ""))
        status_obj = fields.get("status") or {}
        priority_obj = fields.get("priority") or {}
        issuetype_obj = fields.get("issuetype") or {}
        assignee_obj = fields.get("assignee") or {}
        reporter_obj = fields.get("reporter") or {}
        resolution_obj = fields.get("resolution") or {}

        assignee = assignee_obj.get("displayName") or assignee_obj.get("emailAddress") or None
        reporter = reporter_obj.get("displayName") or reporter_obj.get("emailAddress") or None

        sprint_name: str | None = None
        sprint_field = fields.get("sprint") or fields.get("customfield_10020")
        if isinstance(sprint_field, dict):
            sprint_name = sprint_field.get("name")
        elif isinstance(sprint_field, list) and sprint_field:
            active = [s for s in sprint_field if isinstance(s, dict) and s.get("state") == "active"]
            chosen = active[0] if active else sprint_field[-1]
            if isinstance(chosen, dict):
                sprint_name = chosen.get("name")
            elif isinstance(chosen, str):
                sprint_name = chosen
        elif isinstance(sprint_field, str):
            sprint_name = sprint_field

        story_points_raw = fields.get("story_points")
        if story_points_raw is None:
            story_points_raw = fields.get("customfield_10016")
        story_points = float(story_points_raw) if story_points_raw is not None else None

        components = [
            str(c.get("name", ""))
            for c in (fields.get("components") or [])
            if isinstance(c, dict) and c.get("name")
        ]

        return cls(
            key=key,
            project=project,
            summary=str(fields.get("summary") or ""),
            description=_extract_adf_text(fields.get("description")).strip(),
            issue_type=str(issuetype_obj.get("name") or "Task"),
            status=str(status_obj.get("name") or "To Do"),
            priority=str(priority_obj.get("name") or "Medium"),
            assignee=assignee,
            reporter=reporter,
            sprint=sprint_name,
            labels=[str(lbl) for lbl in (fields.get("labels") or [])],
            components=components,
            story_points=story_points,
            resolution=resolution_obj.get("name") if isinstance(resolution_obj, dict) else None,
            created=str(fields.get("created") or ""),
            updated=str(fields.get("updated") or ""),
            status_changed_at=fields.get("statuscategorychangedate") or None,
        )
