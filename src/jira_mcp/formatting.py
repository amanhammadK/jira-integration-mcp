"""Human-readable plain-text formatters for CLI subcommands."""

from __future__ import annotations

from typing import Any

from jira_mcp.jql import ValidationResult
from jira_mcp.models import Issue


def format_validation(res: ValidationResult) -> str:
    lines: list[str] = []
    status = "VALID" if res.valid else "INVALID"
    lines.append(f"JQL Validation: {status}")
    if res.normalized_jql is not None:
        lines.append(f"Normalized:     {res.normalized_jql or '(empty - matches all)'}")
    if res.fields_referenced:
        lines.append(f"Fields:         {', '.join(res.fields_referenced)}")
    if res.order_by:
        order_str = ", ".join(f"{o['field']} {o['direction']}" for o in res.order_by)
        lines.append(f"Order By:       {order_str}")
    for err in res.errors:
        lines.append(f"Error (pos {err['position']}): {err['message']}")
    for warn in res.warnings:
        lines.append(f"Warning:        {warn}")
    return "\n".join(lines)


def format_search_table(res: dict[str, Any]) -> str:
    issues = res.get("issues") or []
    lines = [
        f"Matched {res.get('total', len(issues))} issue(s) [backend={res.get('backend', 'local')}]"
    ]
    if not issues:
        return "\n".join(lines)

    header = f"{'KEY':<10} {'TYPE':<8} {'PRIORITY':<9} {'STATUS':<13} {'ASSIGNEE':<15} SUMMARY"
    lines.append(header)
    lines.append("-" * len(header))
    for item in issues:
        key = str(item.get("key", ""))[:10]
        itype = str(item.get("issue_type", ""))[:8]
        prio = str(item.get("priority", ""))[:9]
        status = str(item.get("status", ""))[:13]
        assignee = str(item.get("assignee") or "Unassigned")[:15]
        summary = str(item.get("summary", ""))
        lines.append(f"{key:<10} {itype:<8} {prio:<9} {status:<13} {assignee:<15} {summary}")
    return "\n".join(lines)


def format_issue_detail(issue: Issue, transitions: list[str]) -> str:
    lines = [
        f"{issue.key}: {issue.summary}",
        f"Project:     {issue.project} | Type: {issue.issue_type} | Priority: {issue.priority}",
        f"Status:      {issue.status} | Resolution: {issue.resolution or 'Unresolved'}",
        f"Assignee:    {issue.assignee or 'Unassigned'} | Reporter: {issue.reporter or 'Unknown'}",
        f"Sprint:      {issue.sprint or 'None'} | Story Points: {issue.story_points if issue.story_points is not None else 'Unestimated'}",
        f"Labels:      {', '.join(issue.labels) if issue.labels else 'None'}",
        f"Updated:     {issue.updated or 'Unknown'}",
        f"Transitions: {', '.join(transitions) if transitions else 'None'}",
    ]
    if issue.description:
        lines.append("")
        lines.append(issue.description)
    if issue.comments:
        lines.append("")
        lines.append(f"Comments ({len(issue.comments)}):")
        for c in issue.comments:
            lines.append(f"  - [{c.get('created', '')}] {c.get('author', '')}: {c.get('body', '')}")
    return "\n".join(lines)


def format_transition_result(res: dict[str, Any]) -> str:
    mode = "DRY-RUN" if res.get("dry_run") else "APPLIED"
    if res.get("noop"):
        mode = "NO-OP"
    elif not res.get("valid_transition", True):
        mode = "BLOCKED"
    lines = [
        f"Transition [{mode}]: {res['issue_key']} ({res['from_status']} -> {res['to_status']})",
    ]
    if res.get("reason"):
        lines.append(f"Detail:      {res['reason']}")
    if res.get("comment"):
        lines.append(f"Comment:     {res['comment']}")
    avail = res.get("available_transitions") or []
    lines.append(f"Allowed:     {', '.join(avail) if avail else 'None'}")
    return "\n".join(lines)


def format_sprint_health(report: dict[str, Any]) -> str:
    sprint = report.get("sprint") or {}
    sprint_name = sprint.get("name") or "Unscoped"
    metrics = report["metrics"]
    findings = report["findings"]

    lines = [
        f"Sprint Health Audit: {sprint_name} (as of {report['as_of']})",
        f"Health Score: {report['health_score']}/100  |  Risk Level: {report['risk_level'].upper()}",
        (
            f"Progress:     {metrics['done_issues']}/{metrics['total_issues']} issues "
            f"({metrics['completion_pct']}%) | "
            f"{metrics['done_story_points']:g}/{metrics['total_story_points']:g} pts "
            f"({metrics['points_completion_pct']}%)"
        ),
        "",
        "Findings:",
        f"  - Unassigned high-priority bugs: {len(findings['unassigned_high_priority_bugs'])}",
    ]
    for item in findings["unassigned_high_priority_bugs"]:
        lines.append(f"      * {item['key']} [{item['priority']}] {item['summary']}")

    lines.append(
        f"  - Scope creep additions:         {len(findings['scope_creep'])} "
        f"({metrics['scope_creep_points']:g} pts, {metrics['scope_creep_pct']}% of sprint)"
    )
    for item in findings["scope_creep"]:
        hrs = item.get("hours_after_sprint_start")
        hrs_note = f"+{hrs}h after start" if hrs is not None else "tagged"
        lines.append(f"      * {item['key']} ({hrs_note}) {item['summary']}")

    lines.append(f"  - Stale in-progress tickets:     {len(findings['stale_in_progress'])}")
    for item in findings["stale_in_progress"]:
        lines.append(
            f"      * {item['key']} [{item['status']}, {item['days_stale']}d stale, "
            f"owner={item['assignee'] or 'Unassigned'}] {item['summary']}"
        )

    if findings["blocked"]:
        lines.append(f"  - Blocked tickets:               {len(findings['blocked'])}")
        for item in findings["blocked"]:
            lines.append(f"      * {item['key']} [{item['priority']}] {item['summary']}")

    if findings["overloaded_assignees"]:
        lines.append(f"  - Overloaded assignees:          {len(findings['overloaded_assignees'])}")
        for item in findings["overloaded_assignees"]:
            lines.append(
                f"      * {item['assignee']} ({item['active_issues']} active, limit {item['wip_limit']})"
            )

    if findings["unestimated_active"]:
        lines.append(f"  - Unestimated active issues:     {len(findings['unestimated_active'])}")
        for item in findings["unestimated_active"]:
            lines.append(f"      * {item['key']} [{item['status']}] {item['summary']}")

    lines.append("")
    lines.append("Recommendations:")
    for rec in report["recommendations"]:
        lines.append(f"  - {rec}")
    return "\n".join(lines)
