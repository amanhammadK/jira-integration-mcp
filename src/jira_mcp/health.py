"""Sprint-health auditor detecting unassigned high-priority bugs, scope creep, and stale tickets."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from jira_mcp.jql import parse_timestamp
from jira_mcp.models import ACTIVE_STATUSES, DONE_STATUSES, HIGH_PRIORITIES, Issue, Sprint


def _is_bug(issue: Issue) -> bool:
    return issue.issue_type.strip().lower() in {"bug", "defect", "incident"}


def _is_done(issue: Issue) -> bool:
    return issue.status.strip().lower() in DONE_STATUSES


def _is_high_priority(issue: Issue) -> bool:
    return issue.priority.strip().lower() in HIGH_PRIORITIES


def _is_in_progress(issue: Issue) -> bool:
    return issue.status.strip().lower() in ACTIVE_STATUSES


def audit_sprint_health(
    issues: Sequence[Issue],
    *,
    sprint: Sprint | None = None,
    as_of: datetime | None = None,
    stale_days: int = 3,
    scope_creep_grace_hours: int = 24,
    wip_limit_per_assignee: int = 3,
) -> dict[str, Any]:
    """Audit a set of sprint issues and return structured findings, metrics, and health score."""
    ref_time = as_of or datetime.now(timezone.utc)
    if ref_time.tzinfo is None:
        ref_time = ref_time.replace(tzinfo=timezone.utc)

    sprint_start = parse_timestamp(sprint.start_date) if sprint and sprint.start_date else None
    scope_cutoff = (
        sprint_start + timedelta(hours=scope_creep_grace_hours)
        if sprint_start is not None
        else None
    )

    unassigned_high_bugs: list[dict[str, Any]] = []
    scope_creep_items: list[dict[str, Any]] = []
    stale_in_progress: list[dict[str, Any]] = []
    blocked_items: list[dict[str, Any]] = []
    unestimated_items: list[dict[str, Any]] = []
    wip_by_assignee: Counter[str] = Counter()

    status_counts: Counter[str] = Counter()
    total_points = 0.0
    done_points = 0.0
    scope_creep_points = 0.0

    for issue in issues:
        status_counts[issue.status] += 1
        pts = float(issue.story_points) if issue.story_points is not None else 0.0
        total_points += pts
        done = _is_done(issue)
        if done:
            done_points += pts

        # 1. Unassigned high-priority bugs
        if not done and _is_bug(issue) and _is_high_priority(issue) and not issue.assignee:
            unassigned_high_bugs.append(
                {
                    "key": issue.key,
                    "summary": issue.summary,
                    "priority": issue.priority,
                    "status": issue.status,
                    "severity": "critical",
                }
            )

        # 2. Scope creep (added after sprint start + grace period, or tagged scope-creep)
        added_ts_str = issue.added_to_sprint_at or issue.created
        added_dt = parse_timestamp(added_ts_str) if added_ts_str else None
        tagged_creep = any(lbl.lower() in {"scope-creep", "unplanned"} for lbl in issue.labels)
        if (scope_cutoff is not None and added_dt is not None and added_dt > scope_cutoff) or (
            tagged_creep
        ):
            hours_after = (
                round((added_dt - sprint_start).total_seconds() / 3600.0, 1)
                if (sprint_start is not None and added_dt is not None)
                else None
            )
            scope_creep_points += pts
            scope_creep_items.append(
                {
                    "key": issue.key,
                    "summary": issue.summary,
                    "issue_type": issue.issue_type,
                    "story_points": issue.story_points,
                    "added_at": added_ts_str,
                    "hours_after_sprint_start": hours_after,
                    "severity": "high" if (pts >= 5 or _is_high_priority(issue)) else "medium",
                }
            )

        # 3. Stale in-progress / active tickets
        if _is_in_progress(issue):
            if issue.assignee:
                wip_by_assignee[issue.assignee] += 1

            last_touch_str = issue.updated or issue.status_changed_at or issue.created
            last_touch = parse_timestamp(last_touch_str) if last_touch_str else None
            if last_touch is not None:
                delta_days = (ref_time - last_touch).total_seconds() / 86400.0
                if delta_days >= stale_days:
                    stale_in_progress.append(
                        {
                            "key": issue.key,
                            "summary": issue.summary,
                            "status": issue.status,
                            "assignee": issue.assignee,
                            "last_updated": last_touch_str,
                            "days_stale": round(delta_days, 1),
                            "severity": "high" if delta_days >= stale_days * 2 else "medium",
                        }
                    )

        # 4. Blocked tickets
        if issue.status.strip().lower() == "blocked":
            blocked_items.append(
                {
                    "key": issue.key,
                    "summary": issue.summary,
                    "assignee": issue.assignee,
                    "priority": issue.priority,
                    "severity": "high" if _is_high_priority(issue) else "medium",
                }
            )

        # 5. Unestimated active issues
        if not done and issue.story_points is None:
            unestimated_items.append(
                {
                    "key": issue.key,
                    "summary": issue.summary,
                    "status": issue.status,
                    "issue_type": issue.issue_type,
                    "severity": "low",
                }
            )

    overloaded_assignees = [
        {"assignee": person, "active_issues": count, "wip_limit": wip_limit_per_assignee}
        for person, count in sorted(wip_by_assignee.items())
        if count > wip_limit_per_assignee
    ]

    # Deterministic penalty-based health score (0-100)
    score = 100
    score -= len(unassigned_high_bugs) * 20
    score -= len(stale_in_progress) * 12
    score -= len(scope_creep_items) * 10
    score -= len(blocked_items) * 8
    score -= len(overloaded_assignees) * 8
    score -= min(len(unestimated_items) * 3, 12)
    score = max(0, min(100, score))

    if score >= 85 and not unassigned_high_bugs:
        risk_level = "healthy"
    elif score >= 65:
        risk_level = "watch"
    elif score >= 40:
        risk_level = "at_risk"
    else:
        risk_level = "critical"

    total_issues = len(issues)
    done_count = sum(1 for i in issues if _is_done(i))
    completion_pct = round((done_count / total_issues) * 100.0, 1) if total_issues else 0.0
    points_completion_pct = round((done_points / total_points) * 100.0, 1) if total_points else 0.0
    scope_creep_pct = (
        round((len(scope_creep_items) / total_issues) * 100.0, 1) if total_issues else 0.0
    )

    recommendations: list[str] = []
    if unassigned_high_bugs:
        keys = ", ".join(b["key"] for b in unassigned_high_bugs)
        recommendations.append(f"Assign owners immediately to high-priority bug(s): {keys}.")
    if stale_in_progress:
        keys = ", ".join(s["key"] for s in stale_in_progress)
        recommendations.append(
            f"Triage stale in-progress ticket(s) inactive for >= {stale_days}d: {keys}."
        )
    if scope_creep_items:
        keys = ", ".join(s["key"] for s in scope_creep_items)
        recommendations.append(
            f"Review mid-sprint scope additions ({len(scope_creep_items)} issue(s), {scope_creep_points:g} pts): {keys}."
        )
    if blocked_items:
        keys = ", ".join(b["key"] for b in blocked_items)
        recommendations.append(f"Escalate blocker dependencies on: {keys}.")
    if overloaded_assignees:
        names = ", ".join(o["assignee"] for o in overloaded_assignees)
        recommendations.append(
            f"Rebalance active WIP exceeding {wip_limit_per_assignee} for: {names}."
        )
    if unestimated_items:
        keys = ", ".join(u["key"] for u in unestimated_items)
        recommendations.append(f"Add story point estimates to active issue(s): {keys}.")
    if not recommendations:
        recommendations.append("Sprint hygiene checks passed with no active risk flags.")

    return {
        "sprint": sprint.to_dict() if sprint else None,
        "as_of": ref_time.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "thresholds": {
            "stale_days": stale_days,
            "scope_creep_grace_hours": scope_creep_grace_hours,
            "wip_limit_per_assignee": wip_limit_per_assignee,
        },
        "health_score": score,
        "risk_level": risk_level,
        "metrics": {
            "total_issues": total_issues,
            "done_issues": done_count,
            "completion_pct": completion_pct,
            "total_story_points": total_points,
            "done_story_points": done_points,
            "points_completion_pct": points_completion_pct,
            "scope_creep_issues": len(scope_creep_items),
            "scope_creep_points": scope_creep_points,
            "scope_creep_pct": scope_creep_pct,
            "status_breakdown": dict(status_counts),
        },
        "findings": {
            "unassigned_high_priority_bugs": unassigned_high_bugs,
            "scope_creep": scope_creep_items,
            "stale_in_progress": stale_in_progress,
            "blocked": blocked_items,
            "overloaded_assignees": overloaded_assignees,
            "unestimated_active": unestimated_items,
        },
        "recommendations": recommendations,
    }
