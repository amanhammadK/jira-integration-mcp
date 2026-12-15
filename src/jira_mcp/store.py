"""Issue storage backends: local JSON, local SQLite, and live Jira REST API v3."""

from __future__ import annotations

import base64
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from jira_mcp.jql import evaluate_jql, validate_jql
from jira_mcp.models import DONE_STATUSES, Issue, Sprint


class StoreError(RuntimeError):
    """Base error for store and backend failures."""


class IssueNotFoundError(StoreError):
    """Raised when an issue key does not exist in the store."""


class InvalidTransitionError(StoreError):
    """Raised when a requested workflow transition is not allowed."""


class IssueStore(Protocol):
    """Unified interface across local (JSON/SQLite) and live Jira REST API v3 stores."""

    backend_name: str

    def search(
        self,
        jql: str,
        *,
        limit: int = 50,
        start_at: int = 0,
        current_user: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]: ...

    def get_issue(self, key: str) -> Issue: ...

    def list_transitions(self, key: str) -> list[str]: ...

    def transition_issue(
        self,
        key: str,
        target_status: str,
        *,
        comment: str | None = None,
        dry_run: bool = True,
        actor: str = "jira-mcp",
    ) -> dict[str, Any]: ...

    def list_sprints(self) -> list[Sprint]: ...

    def get_sprint_context(
        self, *, sprint: str | None = None, project: str | None = None
    ) -> tuple[Sprint | None, list[Issue]]: ...


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _match_transition_name(target_status: str, allowed: list[str]) -> str | None:
    target_lower = target_status.strip().lower()
    for name in allowed:
        if name.lower() == target_lower:
            return name
    return None


def _build_transition_result(
    *,
    issue: Issue,
    target_status: str,
    comment: str | None,
    dry_run: bool,
    applied: bool,
    valid_transition: bool,
    available: list[str],
    noop: bool = False,
    reason: str | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "issue_key": issue.key,
        "summary": issue.summary,
        "from_status": issue.status,
        "to_status": target_status,
        "dry_run": dry_run,
        "applied": applied,
        "noop": noop,
        "valid_transition": valid_transition,
        "available_transitions": available,
        "comment": comment,
    }
    if reason:
        result["reason"] = reason
    if dry_run:
        result["planned_mutation"] = {
            "issue_key": issue.key,
            "set_status": target_status,
            "add_comment": comment,
        }
    return result


# --- Local JSON Store ---


class JsonIssueStore:
    """Deterministic local JSON file store for offline triage and testing."""

    backend_name = "json"

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        if not self.path.exists():
            raise StoreError(f"JSON store file not found: {self.path}")
        self._data: dict[str, Any] = {}
        self._sprints: list[Sprint] = []
        self._issues: list[Issue] = []
        self._transition_log: list[dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise StoreError(f"Failed to read JSON store {self.path}: {exc}") from exc

        if isinstance(raw, list):
            self._data = {"sprints": [], "issues": raw, "transition_log": []}
        elif isinstance(raw, dict):
            self._data = raw
        else:
            raise StoreError("JSON store root must be an object or list of issues")

        self._sprints = [Sprint.from_dict(s) for s in self._data.get("sprints", [])]
        self._issues = [Issue.from_dict(i) for i in self._data.get("issues", [])]
        self._transition_log = list(self._data.get("transition_log", []))

    def _save(self) -> None:
        payload = {
            "sprints": [s.to_dict() for s in self._sprints],
            "issues": [i.to_dict() for i in self._issues],
            "transition_log": self._transition_log,
        }
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.path)

    def _find_issue(self, key: str) -> Issue:
        key_upper = key.strip().upper()
        for issue in self._issues:
            if issue.key.upper() == key_upper:
                return issue
        raise IssueNotFoundError(f"Issue {key!r} not found")

    def search(
        self,
        jql: str,
        *,
        limit: int = 50,
        start_at: int = 0,
        current_user: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        validation = validate_jql(jql)
        if not validation.valid:
            first_err = validation.errors[0]["message"] if validation.errors else "Invalid JQL"
            raise StoreError(f"JQL syntax error: {first_err}")

        matched = evaluate_jql(jql, self._issues, current_user=current_user, now=now)
        total = len(matched)
        sliced = matched[start_at : start_at + max(0, limit)]
        return {
            "backend": self.backend_name,
            "jql": jql,
            "normalized_jql": validation.normalized_jql,
            "total": total,
            "start_at": start_at,
            "limit": limit,
            "issues": [issue.to_dict() for issue in sliced],
        }

    def get_issue(self, key: str) -> Issue:
        return self._find_issue(key)

    def list_transitions(self, key: str) -> list[str]:
        return self._find_issue(key).available_transitions()

    def transition_issue(
        self,
        key: str,
        target_status: str,
        *,
        comment: str | None = None,
        dry_run: bool = True,
        actor: str = "jira-mcp",
    ) -> dict[str, Any]:
        issue = self._find_issue(key)
        available = issue.available_transitions()

        if issue.status.lower() == target_status.strip().lower():
            return _build_transition_result(
                issue=issue,
                target_status=issue.status,
                comment=comment,
                dry_run=dry_run,
                applied=False,
                valid_transition=True,
                available=available,
                noop=True,
                reason=f"Issue {issue.key} is already in status {issue.status!r}",
            )

        matched_target = _match_transition_name(target_status, available)
        if matched_target is None:
            if dry_run:
                return _build_transition_result(
                    issue=issue,
                    target_status=target_status,
                    comment=comment,
                    dry_run=True,
                    applied=False,
                    valid_transition=False,
                    available=available,
                    reason=(
                        f"Transition from {issue.status!r} to {target_status!r} is not permitted. "
                        f"Allowed targets: {', '.join(available)}"
                    ),
                )
            raise InvalidTransitionError(
                f"Cannot transition {issue.key} from {issue.status!r} to {target_status!r}. "
                f"Allowed targets: {', '.join(available)}"
            )

        if dry_run:
            return _build_transition_result(
                issue=issue,
                target_status=matched_target,
                comment=comment,
                dry_run=True,
                applied=False,
                valid_transition=True,
                available=available,
                reason="Dry-run mode active: no changes written. Pass dry_run=false (or --execute) to apply.",
            )

        prev_status = issue.status
        now_iso = _utc_now_iso()
        issue.status = matched_target
        issue.updated = now_iso
        issue.status_changed_at = now_iso
        if matched_target.lower() in DONE_STATUSES and not issue.resolution:
            issue.resolution = "Done"
        elif matched_target.lower() not in DONE_STATUSES:
            issue.resolution = None

        if comment:
            issue.comments.append({"author": actor, "created": now_iso, "body": comment})

        self._transition_log.append(
            {
                "timestamp": now_iso,
                "issue_key": issue.key,
                "from_status": prev_status,
                "to_status": matched_target,
                "actor": actor,
                "comment": comment,
            }
        )
        self._save()

        return {
            "issue_key": issue.key,
            "summary": issue.summary,
            "from_status": prev_status,
            "to_status": matched_target,
            "dry_run": False,
            "applied": True,
            "noop": False,
            "valid_transition": True,
            "available_transitions": issue.available_transitions(),
            "comment": comment,
            "updated_at": now_iso,
        }

    def list_sprints(self) -> list[Sprint]:
        return list(self._sprints)

    def get_sprint_context(
        self, *, sprint: str | None = None, project: str | None = None
    ) -> tuple[Sprint | None, list[Issue]]:
        chosen_sprint = _select_sprint(self._sprints, sprint)
        issues = list(self._issues)
        if project:
            proj_upper = project.strip().upper()
            issues = [i for i in issues if i.project.upper() == proj_upper]
        if sprint:
            sprint_lower = sprint.strip().lower()
            issues = [i for i in issues if (i.sprint or "").lower() == sprint_lower]
        elif chosen_sprint is not None:
            sprint_lower = chosen_sprint.name.lower()
            issues = [i for i in issues if (i.sprint or "").lower() == sprint_lower]
        return chosen_sprint, issues


# --- Local SQLite Store ---


class SqliteIssueStore:
    """SQLite-backed local Jira issue store for offline triage and deterministic tests."""

    backend_name = "sqlite"

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sprints (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL UNIQUE,
                    state TEXT NOT NULL,
                    start_date TEXT,
                    end_date TEXT,
                    goal TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS issues (
                    key TEXT PRIMARY KEY,
                    project TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    issue_type TEXT NOT NULL DEFAULT 'Task',
                    status TEXT NOT NULL DEFAULT 'To Do',
                    priority TEXT NOT NULL DEFAULT 'Medium',
                    assignee TEXT,
                    reporter TEXT,
                    sprint TEXT,
                    labels_json TEXT NOT NULL DEFAULT '[]',
                    components_json TEXT NOT NULL DEFAULT '[]',
                    story_points REAL,
                    resolution TEXT,
                    created TEXT NOT NULL DEFAULT '',
                    updated TEXT NOT NULL DEFAULT '',
                    added_to_sprint_at TEXT,
                    status_changed_at TEXT,
                    comments_json TEXT NOT NULL DEFAULT '[]',
                    transitions_json TEXT
                );

                CREATE TABLE IF NOT EXISTS transition_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    issue_key TEXT NOT NULL,
                    from_status TEXT NOT NULL,
                    to_status TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    comment TEXT
                );
                """
            )

    def seed(self, sprints: list[Sprint], issues: list[Issue]) -> None:
        """Populate sprints and issues into the SQLite store (upsert)."""
        with self._connect() as conn:
            for sp in sprints:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO sprints (id, name, state, start_date, end_date, goal)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (sp.id, sp.name, sp.state, sp.start_date, sp.end_date, sp.goal),
                )
            for issue in issues:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO issues (
                        key, project, summary, description, issue_type, status, priority,
                        assignee, reporter, sprint, labels_json, components_json,
                        story_points, resolution, created, updated,
                        added_to_sprint_at, status_changed_at, comments_json, transitions_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        issue.key,
                        issue.project,
                        issue.summary,
                        issue.description,
                        issue.issue_type,
                        issue.status,
                        issue.priority,
                        issue.assignee,
                        issue.reporter,
                        issue.sprint,
                        json.dumps(issue.labels),
                        json.dumps(issue.components),
                        issue.story_points,
                        issue.resolution,
                        issue.created,
                        issue.updated,
                        issue.added_to_sprint_at,
                        issue.status_changed_at,
                        json.dumps(issue.comments),
                        json.dumps(issue.transitions) if issue.transitions is not None else None,
                    ),
                )

    @staticmethod
    def _row_to_issue(row: sqlite3.Row) -> Issue:
        transitions_raw = row["transitions_json"]
        return Issue(
            key=row["key"],
            project=row["project"],
            summary=row["summary"],
            description=row["description"],
            issue_type=row["issue_type"],
            status=row["status"],
            priority=row["priority"],
            assignee=row["assignee"],
            reporter=row["reporter"],
            sprint=row["sprint"],
            labels=json.loads(row["labels_json"]),
            components=json.loads(row["components_json"]),
            story_points=row["story_points"],
            resolution=row["resolution"],
            created=row["created"],
            updated=row["updated"],
            added_to_sprint_at=row["added_to_sprint_at"],
            status_changed_at=row["status_changed_at"],
            comments=json.loads(row["comments_json"]),
            transitions=json.loads(transitions_raw) if transitions_raw is not None else None,
        )

    def _all_issues(self) -> list[Issue]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM issues").fetchall()
        return [self._row_to_issue(r) for r in rows]

    def search(
        self,
        jql: str,
        *,
        limit: int = 50,
        start_at: int = 0,
        current_user: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        validation = validate_jql(jql)
        if not validation.valid:
            first_err = validation.errors[0]["message"] if validation.errors else "Invalid JQL"
            raise StoreError(f"JQL syntax error: {first_err}")

        matched = evaluate_jql(jql, self._all_issues(), current_user=current_user, now=now)
        total = len(matched)
        sliced = matched[start_at : start_at + max(0, limit)]
        return {
            "backend": self.backend_name,
            "jql": jql,
            "normalized_jql": validation.normalized_jql,
            "total": total,
            "start_at": start_at,
            "limit": limit,
            "issues": [issue.to_dict() for issue in sliced],
        }

    def get_issue(self, key: str) -> Issue:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM issues WHERE UPPER(key) = UPPER(?)", (key.strip(),)
            ).fetchone()
        if row is None:
            raise IssueNotFoundError(f"Issue {key!r} not found")
        return self._row_to_issue(row)

    def list_transitions(self, key: str) -> list[str]:
        return self.get_issue(key).available_transitions()

    def transition_issue(
        self,
        key: str,
        target_status: str,
        *,
        comment: str | None = None,
        dry_run: bool = True,
        actor: str = "jira-mcp",
    ) -> dict[str, Any]:
        issue = self.get_issue(key)
        available = issue.available_transitions()

        if issue.status.lower() == target_status.strip().lower():
            return _build_transition_result(
                issue=issue,
                target_status=issue.status,
                comment=comment,
                dry_run=dry_run,
                applied=False,
                valid_transition=True,
                available=available,
                noop=True,
                reason=f"Issue {issue.key} is already in status {issue.status!r}",
            )

        matched_target = _match_transition_name(target_status, available)
        if matched_target is None:
            if dry_run:
                return _build_transition_result(
                    issue=issue,
                    target_status=target_status,
                    comment=comment,
                    dry_run=True,
                    applied=False,
                    valid_transition=False,
                    available=available,
                    reason=(
                        f"Transition from {issue.status!r} to {target_status!r} is not permitted. "
                        f"Allowed targets: {', '.join(available)}"
                    ),
                )
            raise InvalidTransitionError(
                f"Cannot transition {issue.key} from {issue.status!r} to {target_status!r}. "
                f"Allowed targets: {', '.join(available)}"
            )

        if dry_run:
            return _build_transition_result(
                issue=issue,
                target_status=matched_target,
                comment=comment,
                dry_run=True,
                applied=False,
                valid_transition=True,
                available=available,
                reason="Dry-run mode active: no changes written. Pass dry_run=false (or --execute) to apply.",
            )

        prev_status = issue.status
        now_iso = _utc_now_iso()
        new_resolution = (
            (issue.resolution or "Done") if matched_target.lower() in DONE_STATUSES else None
        )
        new_comments = list(issue.comments)
        if comment:
            new_comments.append({"author": actor, "created": now_iso, "body": comment})

        with self._connect() as conn:
            conn.execute(
                """
                UPDATE issues
                SET status = ?, resolution = ?, updated = ?, status_changed_at = ?, comments_json = ?
                WHERE key = ?
                """,
                (
                    matched_target,
                    new_resolution,
                    now_iso,
                    now_iso,
                    json.dumps(new_comments),
                    issue.key,
                ),
            )
            conn.execute(
                """
                INSERT INTO transition_log (timestamp, issue_key, from_status, to_status, actor, comment)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (now_iso, issue.key, prev_status, matched_target, actor, comment),
            )

        updated_issue = self.get_issue(issue.key)
        return {
            "issue_key": updated_issue.key,
            "summary": updated_issue.summary,
            "from_status": prev_status,
            "to_status": matched_target,
            "dry_run": False,
            "applied": True,
            "noop": False,
            "valid_transition": True,
            "available_transitions": updated_issue.available_transitions(),
            "comment": comment,
            "updated_at": now_iso,
        }

    def list_sprints(self) -> list[Sprint]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM sprints").fetchall()
        return [
            Sprint(
                id=r["id"],
                name=r["name"],
                state=r["state"],
                start_date=r["start_date"],
                end_date=r["end_date"],
                goal=r["goal"],
            )
            for r in rows
        ]

    def get_sprint_context(
        self, *, sprint: str | None = None, project: str | None = None
    ) -> tuple[Sprint | None, list[Issue]]:
        sprints = self.list_sprints()
        chosen = _select_sprint(sprints, sprint)
        issues = self._all_issues()
        if project:
            proj_upper = project.strip().upper()
            issues = [i for i in issues if i.project.upper() == proj_upper]
        if sprint:
            sprint_lower = sprint.strip().lower()
            issues = [i for i in issues if (i.sprint or "").lower() == sprint_lower]
        elif chosen is not None:
            sprint_lower = chosen.name.lower()
            issues = [i for i in issues if (i.sprint or "").lower() == sprint_lower]
        return chosen, issues


# --- Live Jira REST API v3 Store ---


class JiraApiStore:
    """Live Jira Cloud REST API v3 client using Python stdlib urllib."""

    backend_name = "jira-api-v3"

    def __init__(
        self,
        base_url: str,
        *,
        email: str | None = None,
        api_token: str | None = None,
        bearer_token: str | None = None,
        timeout: float = 20.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.email = email
        self.api_token = api_token
        self.bearer_token = bearer_token
        self.timeout = timeout

    def _auth_header(self) -> str:
        if self.bearer_token:
            return f"Bearer {self.bearer_token}"
        if self.email and self.api_token:
            raw = f"{self.email}:{self.api_token}".encode()
            encoded = base64.b64encode(raw).decode("ascii")
            return f"Basic {encoded}"
        raise StoreError(
            "Jira credentials missing: set JIRA_EMAIL + JIRA_API_TOKEN or JIRA_BEARER_TOKEN"
        )

    def _request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        headers = {
            "Accept": "application/json",
            "Authorization": self._auth_header(),
        }
        data: bytes | None = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = Request(url, data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8")
                return json.loads(body) if body.strip() else {}
        except HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            if exc.code == 404:
                raise IssueNotFoundError(f"Jira resource not found ({path}): {err_body}") from exc
            raise StoreError(f"Jira API HTTP {exc.code} on {method} {path}: {err_body}") from exc
        except URLError as exc:
            raise StoreError(f"Failed to reach Jira API at {self.base_url}: {exc.reason}") from exc

    def search(
        self,
        jql: str,
        *,
        limit: int = 50,
        start_at: int = 0,
        current_user: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        validation = validate_jql(jql)
        if not validation.valid:
            first_err = validation.errors[0]["message"] if validation.errors else "Invalid JQL"
            raise StoreError(f"JQL syntax error: {first_err}")

        body = {
            "jql": jql,
            "maxResults": limit,
            "fields": [
                "summary",
                "description",
                "status",
                "priority",
                "issuetype",
                "assignee",
                "reporter",
                "project",
                "labels",
                "components",
                "resolution",
                "created",
                "updated",
                "statuscategorychangedate",
                "customfield_10016",
                "customfield_10020",
            ],
        }
        data = self._request("POST", "/rest/api/3/search/jql", body)
        raw_issues = data.get("issues") or []
        issues = [Issue.from_jira_api_v3(raw) for raw in raw_issues]
        total = int(data.get("total", len(issues)))
        return {
            "backend": self.backend_name,
            "jql": jql,
            "normalized_jql": validation.normalized_jql,
            "total": total,
            "start_at": start_at,
            "limit": limit,
            "issues": [i.to_dict() for i in issues],
        }

    def get_issue(self, key: str) -> Issue:
        safe_key = quote(key.strip(), safe="")
        data = self._request("GET", f"/rest/api/3/issue/{safe_key}")
        return Issue.from_jira_api_v3(data)

    def _fetch_transitions(self, key: str) -> list[dict[str, str]]:
        safe_key = quote(key.strip(), safe="")
        data = self._request("GET", f"/rest/api/3/issue/{safe_key}/transitions")
        results: list[dict[str, str]] = []
        for item in data.get("transitions") or []:
            to_obj = item.get("to") or {}
            results.append(
                {
                    "id": str(item.get("id", "")),
                    "name": str(item.get("name", "")),
                    "to_status": str(to_obj.get("name") or item.get("name") or ""),
                }
            )
        return results

    def list_transitions(self, key: str) -> list[str]:
        return [t["to_status"] for t in self._fetch_transitions(key)]

    def transition_issue(
        self,
        key: str,
        target_status: str,
        *,
        comment: str | None = None,
        dry_run: bool = True,
        actor: str = "jira-mcp",
    ) -> dict[str, Any]:
        issue = self.get_issue(key)
        transitions = self._fetch_transitions(key)
        available = [t["to_status"] for t in transitions]

        if issue.status.lower() == target_status.strip().lower():
            return _build_transition_result(
                issue=issue,
                target_status=issue.status,
                comment=comment,
                dry_run=dry_run,
                applied=False,
                valid_transition=True,
                available=available,
                noop=True,
                reason=f"Issue {issue.key} is already in status {issue.status!r}",
            )

        target_lower = target_status.strip().lower()
        chosen = next(
            (
                t
                for t in transitions
                if t["to_status"].lower() == target_lower or t["name"].lower() == target_lower
            ),
            None,
        )

        if chosen is None:
            if dry_run:
                return _build_transition_result(
                    issue=issue,
                    target_status=target_status,
                    comment=comment,
                    dry_run=True,
                    applied=False,
                    valid_transition=False,
                    available=available,
                    reason=(
                        f"No Jira workflow transition to {target_status!r} available from {issue.status!r}. "
                        f"Available: {', '.join(available)}"
                    ),
                )
            raise InvalidTransitionError(
                f"No Jira workflow transition to {target_status!r} available for {issue.key}"
            )

        if dry_run:
            return _build_transition_result(
                issue=issue,
                target_status=chosen["to_status"],
                comment=comment,
                dry_run=True,
                applied=False,
                valid_transition=True,
                available=available,
                reason="Dry-run mode active: Jira API transition NOT executed.",
            )

        payload: dict[str, Any] = {"transition": {"id": chosen["id"]}}
        if comment:
            payload["update"] = {
                "comment": [
                    {
                        "add": {
                            "body": {
                                "type": "doc",
                                "version": 1,
                                "content": [
                                    {
                                        "type": "paragraph",
                                        "content": [{"type": "text", "text": comment}],
                                    }
                                ],
                            }
                        }
                    }
                ]
            }

        safe_key = quote(issue.key, safe="")
        self._request("POST", f"/rest/api/3/issue/{safe_key}/transitions", payload)
        return {
            "issue_key": issue.key,
            "summary": issue.summary,
            "from_status": issue.status,
            "to_status": chosen["to_status"],
            "dry_run": False,
            "applied": True,
            "noop": False,
            "valid_transition": True,
            "available_transitions": self.list_transitions(issue.key),
            "comment": comment,
            "transition_id": chosen["id"],
        }

    def list_sprints(self) -> list[Sprint]:
        return []

    def get_sprint_context(
        self, *, sprint: str | None = None, project: str | None = None
    ) -> tuple[Sprint | None, list[Issue]]:
        clauses: list[str] = []
        if project:
            clauses.append(f'project = "{project}"')
        if sprint:
            clauses.append(f'sprint = "{sprint}"')
        else:
            clauses.append("sprint in openSprints()")
        jql = " AND ".join(clauses)
        res = self.search(jql, limit=200)
        issues = [Issue.from_dict(item) for item in res["issues"]]
        sprint_obj = Sprint(id="live", name=sprint or "Active Sprint", state="active")
        return sprint_obj, issues


def _select_sprint(sprints: list[Sprint], name: str | None) -> Sprint | None:
    if name:
        lower = name.strip().lower()
        for sp in sprints:
            if sp.name.lower() == lower or sp.id.lower() == lower:
                return sp
        return Sprint(id=name, name=name, state="unknown")
    for sp in sprints:
        if sp.state.lower() == "active":
            return sp
    return sprints[0] if sprints else None


# --- Sample Seed Dataset & Store Factory ---


def sample_dataset() -> tuple[list[Sprint], list[Issue]]:
    """Build a realistic deterministic sample sprint dataset for offline triage."""
    sprints = [
        Sprint(
            id="sprint-42",
            name="Sprint 42",
            state="active",
            start_date="2026-06-01T09:00:00Z",
            end_date="2026-06-15T17:00:00Z",
            goal="Stabilize checkout webhook retries and cut p95 API latency below 180ms",
        ),
        Sprint(
            id="sprint-41",
            name="Sprint 41",
            state="closed",
            start_date="2026-05-18T09:00:00Z",
            end_date="2026-06-01T09:00:00Z",
            goal="Ship billing ledger exports",
        ),
    ]
    issues = [
        Issue(
            key="ENG-101",
            project="ENG",
            summary="Webhook retry worker drops idempotency key on 502",
            description="Retried webhook events create duplicate charges when gateway returns 502.",
            issue_type="Bug",
            status="To Do",
            priority="Highest",
            assignee=None,
            reporter="priya.nair",
            sprint="Sprint 42",
            labels=["payments", "webhooks"],
            components=["checkout"],
            story_points=5.0,
            created="2026-05-30T14:00:00Z",
            updated="2026-06-02T10:00:00Z",
            added_to_sprint_at="2026-06-01T09:00:00Z",
        ),
        Issue(
            key="ENG-102",
            project="ENG",
            summary="Connection pool leaks sockets during Postgres failover",
            description="Pool checkout times out after primary switchover until workers restart.",
            issue_type="Bug",
            status="In Progress",
            priority="High",
            assignee="alice.chen",
            reporter="marcus.reed",
            sprint="Sprint 42",
            labels=["database", "reliability"],
            components=["api"],
            story_points=8.0,
            created="2026-05-29T11:30:00Z",
            updated="2026-06-03T08:00:00Z",
            added_to_sprint_at="2026-06-01T09:00:00Z",
            status_changed_at="2026-06-02T09:00:00Z",
        ),
        Issue(
            key="ENG-103",
            project="ENG",
            summary="Add cursor pagination to /v3/events endpoint",
            description="Replace offset pagination to keep p95 below 180ms on large tenants.",
            issue_type="Story",
            status="In Review",
            priority="Medium",
            assignee="alice.chen",
            reporter="alice.chen",
            sprint="Sprint 42",
            labels=["api", "performance"],
            components=["api"],
            story_points=5.0,
            created="2026-05-28T16:00:00Z",
            updated="2026-06-09T15:30:00Z",
            added_to_sprint_at="2026-06-01T09:00:00Z",
            status_changed_at="2026-06-09T14:00:00Z",
        ),
        Issue(
            key="ENG-104",
            project="ENG",
            summary="Cache JWKS signing keys in memory with 15m TTL",
            description="Avoid hitting identity provider on every authenticated request.",
            issue_type="Task",
            status="Done",
            priority="Medium",
            assignee="devon.park",
            reporter="alice.chen",
            sprint="Sprint 42",
            labels=["auth", "performance"],
            components=["auth"],
            story_points=3.0,
            resolution="Done",
            created="2026-05-27T10:00:00Z",
            updated="2026-06-06T12:00:00Z",
            added_to_sprint_at="2026-06-01T09:00:00Z",
            status_changed_at="2026-06-06T12:00:00Z",
        ),
        Issue(
            key="ENG-105",
            project="ENG",
            summary="Backfill missing invoice PDFs for EU enterprise accounts",
            description="Ad-hoc request added mid-sprint after customer escalation.",
            issue_type="Task",
            status="To Do",
            priority="High",
            assignee="devon.park",
            reporter="elena.vance",
            sprint="Sprint 42",
            labels=["billing", "escalation"],
            components=["billing"],
            story_points=5.0,
            created="2026-06-05T13:15:00Z",
            updated="2026-06-05T13:15:00Z",
            added_to_sprint_at="2026-06-05T14:00:00Z",
        ),
        Issue(
            key="ENG-106",
            project="ENG",
            summary="Migrate webhook signing secret rotation to KMS envelope",
            description="Waiting on security review of key policy before rollout.",
            issue_type="Story",
            status="Blocked",
            priority="Medium",
            assignee="marcus.reed",
            reporter="priya.nair",
            sprint="Sprint 42",
            labels=["security", "webhooks"],
            components=["checkout"],
            story_points=None,
            created="2026-05-31T09:00:00Z",
            updated="2026-06-04T11:00:00Z",
            added_to_sprint_at="2026-06-01T09:00:00Z",
            status_changed_at="2026-06-04T11:00:00Z",
        ),
        Issue(
            key="OPS-201",
            project="OPS",
            summary="Upgrade staging Redis cluster to 7.2",
            description="Completed during previous sprint.",
            issue_type="Task",
            status="Done",
            priority="Low",
            assignee="marcus.reed",
            reporter="marcus.reed",
            sprint="Sprint 41",
            labels=["infra"],
            components=["redis"],
            story_points=2.0,
            resolution="Done",
            created="2026-05-19T10:00:00Z",
            updated="2026-05-25T16:00:00Z",
            added_to_sprint_at="2026-05-18T09:00:00Z",
        ),
    ]
    return sprints, issues


def write_sample_store(path: str | Path, fmt: str = "json") -> Path:
    """Create a populated local JSON or SQLite store at `path`."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    sprints, issues = sample_dataset()

    if fmt == "sqlite":
        if target.exists():
            target.unlink()
        store = SqliteIssueStore(target)
        store.seed(sprints, issues)
        return target

    payload = {
        "sprints": [s.to_dict() for s in sprints],
        "issues": [i.to_dict() for i in issues],
        "transition_log": [],
    }
    target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return target


def create_store(
    *,
    store_path: str | Path | None = None,
    backend: str = "auto",
) -> IssueStore:
    """Instantiate a local JSON/SQLite store or live Jira API v3 store."""
    resolved_path = store_path or os.environ.get("JIRA_MCP_STORE")
    backend_norm = backend.strip().lower()

    if backend_norm == "jira":
        base_url = os.environ.get("JIRA_BASE_URL", "").strip()
        if not base_url:
            raise StoreError("JIRA_BASE_URL environment variable is required for jira backend")
        return JiraApiStore(
            base_url=base_url,
            email=os.environ.get("JIRA_EMAIL"),
            api_token=os.environ.get("JIRA_API_TOKEN"),
            bearer_token=os.environ.get("JIRA_BEARER_TOKEN"),
        )

    if resolved_path:
        path_obj = Path(resolved_path)
        if backend_norm == "sqlite" or (
            backend_norm == "auto" and path_obj.suffix.lower() in {".db", ".sqlite", ".sqlite3"}
        ):
            return SqliteIssueStore(path_obj)
        return JsonIssueStore(path_obj)

    if backend_norm == "auto" and os.environ.get("JIRA_BASE_URL"):
        return JiraApiStore(
            base_url=os.environ["JIRA_BASE_URL"],
            email=os.environ.get("JIRA_EMAIL"),
            api_token=os.environ.get("JIRA_API_TOKEN"),
            bearer_token=os.environ.get("JIRA_BEARER_TOKEN"),
        )

    raise StoreError(
        "No issue store configured. Pass --store <path.json|path.db>, set JIRA_MCP_STORE, "
        "or configure JIRA_BASE_URL with JIRA_EMAIL and JIRA_API_TOKEN."
    )
