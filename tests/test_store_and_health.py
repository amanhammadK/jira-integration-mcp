"""Tests for local JSON/SQLite stores, dry-run mutation guards, Jira API v3 parsing, and sprint health."""

from __future__ import annotations

import io
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request

import pytest

from jira_mcp.health import audit_sprint_health
from jira_mcp.models import Issue, Sprint
from jira_mcp.store import (
    InvalidTransitionError,
    IssueNotFoundError,
    JiraApiStore,
    JsonIssueStore,
    SqliteIssueStore,
    write_sample_store,
)


@pytest.mark.parametrize("fmt,ext", [("json", ".json"), ("sqlite", ".db")])
def test_store_search_get_and_dry_run_transition_guard(tmp_path: Path, fmt: str, ext: str):
    store_path = write_sample_store(tmp_path / f"issues{ext}", fmt=fmt)
    store = SqliteIssueStore(store_path) if fmt == "sqlite" else JsonIssueStore(store_path)

    search_res = store.search("project = ENG AND type = Bug ORDER BY priority DESC")
    assert search_res["total"] == 2
    assert [i["key"] for i in search_res["issues"]] == ["ENG-101", "ENG-102"]

    # Dry-run transition (default) must NOT mutate state
    preview = store.transition_issue("ENG-101", "In Progress", comment="Picking up bug")
    assert preview["dry_run"] is True
    assert preview["applied"] is False
    assert preview["valid_transition"] is True
    assert store.get_issue("ENG-101").status == "To Do"

    # Invalid workflow transition in dry-run returns valid_transition=False without raising
    invalid_preview = store.transition_issue("ENG-101", "Done", dry_run=True)
    assert invalid_preview["valid_transition"] is False
    assert invalid_preview["applied"] is False

    # Invalid workflow transition with dry_run=False raises InvalidTransitionError
    with pytest.raises(InvalidTransitionError):
        store.transition_issue("ENG-101", "Done", dry_run=False)

    # Valid transition with dry_run=False persists across reload
    applied = store.transition_issue(
        "ENG-101", "In Progress", comment="Investigating 502 retry bug", dry_run=False
    )
    assert applied["applied"] is True
    assert applied["from_status"] == "To Do"
    assert applied["to_status"] == "In Progress"

    reloaded = SqliteIssueStore(store_path) if fmt == "sqlite" else JsonIssueStore(store_path)
    updated_issue = reloaded.get_issue("ENG-101")
    assert updated_issue.status == "In Progress"
    assert updated_issue.comments[-1]["body"] == "Investigating 502 retry bug"

    # No-op transition when already in target status
    noop = reloaded.transition_issue("ENG-101", "In Progress", dry_run=False)
    assert noop["noop"] is True
    assert noop["applied"] is False

    with pytest.raises(IssueNotFoundError):
        reloaded.get_issue("NOPE-999")


def test_jira_api_v3_conversion_and_dry_run_never_posts(monkeypatch):
    raw_issue = {
        "key": "PAY-42",
        "fields": {
            "project": {"key": "PAY"},
            "summary": "Fix webhook timeout",
            "description": {
                "type": "doc",
                "version": 1,
                "content": [
                    {
                        "type": "paragraph",
                        "content": [{"type": "text", "text": "Timeout after 5s on retries."}],
                    }
                ],
            },
            "status": {"name": "To Do"},
            "priority": {"name": "High"},
            "issuetype": {"name": "Bug"},
            "assignee": {"displayName": "Ada Lovelace"},
            "reporter": {"emailAddress": "ops@example.com"},
            "labels": ["payments"],
            "components": [{"name": "checkout"}],
            "customfield_10016": 5,
            "customfield_10020": [{"name": "Sprint 9", "state": "active"}],
            "created": "2026-06-01T10:00:00Z",
            "updated": "2026-06-02T10:00:00Z",
        },
    }
    parsed = Issue.from_jira_api_v3(raw_issue)
    assert parsed.key == "PAY-42"
    assert parsed.description == "Timeout after 5s on retries."
    assert parsed.sprint == "Sprint 9"
    assert parsed.story_points == 5.0
    assert parsed.components == ["checkout"]

    calls: list[tuple[str, str]] = []

    class _FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req: Request, timeout: float = 20.0):
        calls.append((req.get_method(), req.full_url))
        if req.full_url.endswith("/transitions"):
            body = {
                "transitions": [
                    {"id": "21", "name": "Start Progress", "to": {"name": "In Progress"}}
                ]
            }
        else:
            body = raw_issue
        return _FakeResp(json.dumps(body).encode("utf-8"))

    monkeypatch.setattr("jira_mcp.store.urlopen", fake_urlopen)
    api = JiraApiStore(
        "https://example.atlassian.net", email="bot@example.com", api_token="secret-token"
    )
    res = api.transition_issue("PAY-42", "In Progress", dry_run=True)
    assert res["dry_run"] is True
    assert res["valid_transition"] is True
    assert res["applied"] is False
    # Only GET calls were made; zero POST mutations occurred
    assert all(method == "GET" for method, _ in calls)


def test_sprint_health_detects_all_core_risk_signals(tmp_path: Path):
    store_path = write_sample_store(tmp_path / "sprint.json", fmt="json")
    store = JsonIssueStore(store_path)
    sprint, issues = store.get_sprint_context(sprint="Sprint 42")

    as_of = datetime(2026, 6, 10, 12, 0, 0, tzinfo=timezone.utc)
    report = audit_sprint_health(issues, sprint=sprint, as_of=as_of, stale_days=3)

    findings = report["findings"]
    assert [b["key"] for b in findings["unassigned_high_priority_bugs"]] == ["ENG-101"]
    assert [s["key"] for s in findings["scope_creep"]] == ["ENG-105"]
    stale_keys = {s["key"] for s in findings["stale_in_progress"]}
    assert "ENG-102" in stale_keys
    assert "ENG-106" in stale_keys
    assert "ENG-103" not in stale_keys  # updated 1 day before as_of
    assert [b["key"] for b in findings["blocked"]] == ["ENG-106"]
    assert [u["key"] for u in findings["unestimated_active"]] == ["ENG-106"]
    assert report["health_score"] < 65
    assert report["risk_level"] in {"at_risk", "critical"}


def test_sprint_health_clean_sprint_is_healthy():
    sprint = Sprint(
        id="s-1",
        name="Sprint Clean",
        state="active",
        start_date="2026-06-01T09:00:00Z",
        end_date="2026-06-15T17:00:00Z",
    )
    issues = [
        Issue(
            key="ENG-1",
            project="ENG",
            summary="Ship feature A",
            issue_type="Story",
            status="Done",
            priority="Medium",
            assignee="alice",
            sprint="Sprint Clean",
            story_points=3.0,
            created="2026-05-30T10:00:00Z",
            updated="2026-06-09T10:00:00Z",
            added_to_sprint_at="2026-06-01T09:00:00Z",
        ),
        Issue(
            key="ENG-2",
            project="ENG",
            summary="Fix minor UI spacing",
            issue_type="Bug",
            status="In Progress",
            priority="High",
            assignee="bob",
            sprint="Sprint Clean",
            story_points=2.0,
            created="2026-05-31T10:00:00Z",
            updated="2026-06-09T18:00:00Z",
            added_to_sprint_at="2026-06-01T09:30:00Z",
        ),
    ]
    report = audit_sprint_health(
        issues,
        sprint=sprint,
        as_of=datetime(2026, 6, 10, 12, 0, 0, tzinfo=timezone.utc),
    )
    assert report["health_score"] == 100
    assert report["risk_level"] == "healthy"
    assert report["findings"]["unassigned_high_priority_bugs"] == []
    assert report["findings"]["scope_creep"] == []
    assert report["findings"]["stale_in_progress"] == []
