"""Tests for the pure-Python JQL lexer, parser, validator, and evaluator."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from jira_mcp.jql import JQLSyntaxError, evaluate_jql, parse_jql, validate_jql
from jira_mcp.store import sample_dataset


@pytest.fixture()
def issues():
    _, items = sample_dataset()
    return items


def test_jql_project_status_in_and_priority_not_equal(issues):
    jql = 'project = ENG AND status IN ("To Do", "In Progress") AND priority != Low ORDER BY priority DESC'
    matched = evaluate_jql(jql, issues)
    keys = [i.key for i in matched]
    assert keys == ["ENG-101", "ENG-102", "ENG-105"]


def test_jql_or_precedence_and_parentheses(issues):
    jql = '(project = OPS OR priority = Highest) AND status != "In Progress"'
    matched = evaluate_jql(jql, issues)
    assert [i.key for i in matched] == ["ENG-101", "OPS-201"]


def test_jql_assignee_is_empty_and_not_in(issues):
    jql = 'assignee IS EMPTY AND status NOT IN ("Done", "Closed")'
    matched = evaluate_jql(jql, issues)
    assert [i.key for i in matched] == ["ENG-101"]


def test_jql_current_user_function(issues):
    jql = "assignee = currentUser() ORDER BY key ASC"
    matched = evaluate_jql(jql, issues, current_user="alice.chen")
    assert [i.key for i in matched] == ["ENG-102", "ENG-103"]


def test_jql_text_search_and_labels(issues):
    jql = 'summary ~ "webhook" AND labels = webhooks ORDER BY key ASC'
    matched = evaluate_jql(jql, issues)
    assert [i.key for i in matched] == ["ENG-101", "ENG-106"]


def test_jql_relative_date_comparison(issues):
    ref_now = datetime(2026, 6, 10, 12, 0, 0, tzinfo=timezone.utc)
    jql = "project = ENG AND updated >= -5d ORDER BY updated DESC"
    matched = evaluate_jql(jql, issues, now=ref_now)
    assert [i.key for i in matched] == ["ENG-103", "ENG-104", "ENG-105"]


def test_jql_not_expression_and_range_on_priority(issues):
    jql = "NOT (status = Done) AND priority >= High ORDER BY story_points DESC, key ASC"
    matched = evaluate_jql(jql, issues)
    assert [i.key for i in matched] == ["ENG-102", "ENG-101", "ENG-105"]


def test_jql_empty_query_and_order_only(issues):
    all_sorted = evaluate_jql("ORDER BY key DESC", issues)
    assert all_sorted[0].key == "OPS-201"
    assert all_sorted[-1].key == "ENG-101"
    assert len(evaluate_jql("", issues)) == len(issues)


def test_validate_jql_valid_and_normalized():
    res = validate_jql("project=ENG and status in ('To Do','In Progress') order by priority desc")
    assert res.valid is True
    assert res.errors == []
    assert (
        res.normalized_jql
        == 'project = ENG AND status IN ("To Do", "In Progress") ORDER BY priority DESC'
    )
    assert res.has_order_by is True
    assert "project" in res.fields_referenced
    assert "status" in res.fields_referenced


def test_validate_jql_strict_vs_non_strict_unknown_field():
    warn_res = validate_jql('custom_unknown = "abc"', strict=False)
    assert warn_res.valid is True
    assert any("Unknown JQL field" in w for w in warn_res.warnings)

    strict_res = validate_jql('custom_unknown = "abc"', strict=True)
    assert strict_res.valid is False
    assert strict_res.errors[0]["token"] == "custom_unknown"


@pytest.mark.parametrize(
    "bad_jql",
    [
        'project = "unterminated',
        "status IN ()",
        "project == ENG",
        "project = ENG AND",
        "ORDER BY",
        "assignee IS banana",
        "project = ENG )(",
    ],
)
def test_validate_jql_syntax_errors(bad_jql: str):
    res = validate_jql(bad_jql)
    assert res.valid is False
    assert len(res.errors) == 1
    with pytest.raises(JQLSyntaxError):
        parse_jql(bad_jql)
