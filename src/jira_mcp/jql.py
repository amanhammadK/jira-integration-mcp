"""Pure-Python JQL (Jira Query Language) lexer, recursive-descent parser, validator, and evaluator."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from jira_mcp.models import PRIORITY_RANK, Issue

FIELD_ALIASES: dict[str, str] = {
    "key": "key",
    "issuekey": "key",
    "id": "key",
    "project": "project",
    "summary": "summary",
    "description": "description",
    "text": "text",
    "type": "issue_type",
    "issuetype": "issue_type",
    "issue_type": "issue_type",
    "status": "status",
    "priority": "priority",
    "assignee": "assignee",
    "reporter": "reporter",
    "sprint": "sprint",
    "labels": "labels",
    "label": "labels",
    "component": "components",
    "components": "components",
    "story_points": "story_points",
    "storypoints": "story_points",
    "points": "story_points",
    "resolution": "resolution",
    "created": "created",
    "createddate": "created",
    "updated": "updated",
    "updateddate": "updated",
}

TEXT_FIELDS: frozenset[str] = frozenset({"summary", "description", "text"})
LIST_FIELDS: frozenset[str] = frozenset({"labels", "components"})
DATE_FIELDS: frozenset[str] = frozenset({"created", "updated"})
NUMERIC_FIELDS: frozenset[str] = frozenset({"story_points"})
ORDERABLE_FIELDS: frozenset[str] = frozenset(
    {
        "key",
        "project",
        "summary",
        "issue_type",
        "status",
        "priority",
        "assignee",
        "reporter",
        "sprint",
        "story_points",
        "resolution",
        "created",
        "updated",
    }
)

KEYWORDS: frozenset[str] = frozenset(
    {"AND", "OR", "NOT", "IN", "IS", "EMPTY", "NULL", "ORDER", "BY", "ASC", "DESC"}
)

_RELATIVE_TIME_RE = re.compile(r"^([+-]?\d+)\s*([mhdw])$", re.IGNORECASE)
_ISSUE_KEY_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_]*)-(\d+)$")


@dataclass(frozen=True)
class Token:
    """Single lexical token with source offset."""

    kind: str
    value: str
    pos: int


class JQLSyntaxError(ValueError):
    """Raised when a JQL query fails lexical or syntactic analysis."""

    def __init__(self, message: str, pos: int = 0, token: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.pos = pos
        self.token = token

    def to_dict(self) -> dict[str, Any]:
        return {"message": self.message, "position": self.pos, "token": self.token}


# --- AST Nodes ---


@dataclass(frozen=True)
class LiteralValue:
    """Scalar literal (string, number, EMPTY/NULL, or JQL function call)."""

    value: Any
    kind: str  # "string", "number", "empty", "ident", "func"


@dataclass(frozen=True)
class ComparisonExpr:
    """Binary comparison: field op value (or list of values for IN / NOT IN)."""

    field: str
    operator: str  # "=", "!=", "<", "<=", ">", ">=", "~", "!~", "IN", "NOT IN", "IS", "IS NOT"
    operand: LiteralValue | tuple[LiteralValue, ...]
    pos: int = 0


@dataclass(frozen=True)
class NotExpr:
    """Logical negation: NOT expr."""

    expr: Expr


@dataclass(frozen=True)
class LogicalExpr:
    """Logical conjunction or disjunction: left AND/OR right."""

    operator: str  # "AND" | "OR"
    left: Expr
    right: Expr


Expr = ComparisonExpr | NotExpr | LogicalExpr


@dataclass(frozen=True)
class OrderClause:
    """Single ORDER BY specification."""

    field: str
    direction: str = "ASC"  # "ASC" | "DESC"
    pos: int = 0


@dataclass(frozen=True)
class JQLQuery:
    """Parsed JQL query with optional filter AST and ORDER BY list."""

    filter_expr: Expr | None
    order_by: tuple[OrderClause, ...] = ()


@dataclass
class ValidationResult:
    """Result of validating a JQL string."""

    valid: bool
    query: str
    errors: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    normalized_jql: str | None = None
    fields_referenced: list[str] = field(default_factory=list)
    has_order_by: bool = False
    order_by: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "query": self.query,
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "normalized_jql": self.normalized_jql,
            "fields_referenced": list(self.fields_referenced),
            "has_order_by": self.has_order_by,
            "order_by": list(self.order_by),
        }


# --- Lexer ---


def tokenize(jql: str) -> list[Token]:
    """Tokenize a JQL query string into Tokens."""
    tokens: list[Token] = []
    i = 0
    n = len(jql)

    while i < n:
        ch = jql[i]
        if ch.isspace():
            i += 1
            continue

        # Single-char delimiters
        if ch == "(":
            tokens.append(Token("LPAREN", "(", i))
            i += 1
            continue
        if ch == ")":
            tokens.append(Token("RPAREN", ")", i))
            i += 1
            continue
        if ch == ",":
            tokens.append(Token("COMMA", ",", i))
            i += 1
            continue

        # Two-char operators
        two = jql[i : i + 2]
        if two in {"!=", "<=", ">=", "!~"}:
            tokens.append(Token("OP", two, i))
            i += 2
            continue

        # Single-char operators
        if ch in {"=", "<", ">", "~"}:
            tokens.append(Token("OP", ch, i))
            i += 1
            continue

        # Quoted strings
        if ch in {'"', "'"}:
            quote = ch
            start = i
            i += 1
            chars: list[str] = []
            closed = False
            while i < n:
                cur = jql[i]
                if cur == "\\" and i + 1 < n:
                    nxt = jql[i + 1]
                    escape_map = {"n": "\n", "t": "\t", "\\": "\\", '"': '"', "'": "'"}
                    chars.append(escape_map.get(nxt, nxt))
                    i += 2
                    continue
                if cur == quote:
                    closed = True
                    i += 1
                    break
                chars.append(cur)
                i += 1
            if not closed:
                raise JQLSyntaxError(
                    f"Unterminated string literal starting at position {start}", start, quote
                )
            tokens.append(Token("STRING", "".join(chars), start))
            continue

        # Numbers, relative dates (-7d, +2w), dates (2026-06-01), or identifiers
        if ch.isalnum() or ch in {"_", "-", "."}:
            start = i
            while i < n and (jql[i].isalnum() or jql[i] in {"_", "-", ".", ":", "@", "/"}):
                i += 1
            raw = jql[start:i]
            upper = raw.upper()
            if upper in KEYWORDS:
                tokens.append(Token(upper, upper, start))
            elif re.fullmatch(r"-?\d+(?:\.\d+)?", raw):
                tokens.append(Token("NUMBER", raw, start))
            else:
                tokens.append(Token("IDENT", raw, start))
            continue

        raise JQLSyntaxError(f"Unexpected character {ch!r} at position {i}", i, ch)

    tokens.append(Token("EOF", "", n))
    return tokens


# --- Recursive-Descent Parser ---


class _Parser:
    def __init__(self, tokens: Sequence[Token]) -> None:
        self._tokens = tokens
        self._idx = 0

    def _peek(self, offset: int = 0) -> Token:
        pos = min(self._idx + offset, len(self._tokens) - 1)
        return self._tokens[pos]

    def _advance(self) -> Token:
        tok = self._tokens[self._idx]
        if self._idx < len(self._tokens) - 1:
            self._idx += 1
        return tok

    def _expect(self, kind: str, desc: str | None = None) -> Token:
        tok = self._peek()
        if tok.kind != kind:
            expected = desc or kind
            found = tok.value or tok.kind
            raise JQLSyntaxError(
                f"Expected {expected}, got {found!r} at position {tok.pos}",
                tok.pos,
                found,
            )
        return self._advance()

    def parse(self) -> JQLQuery:
        if self._peek().kind == "EOF":
            return JQLQuery(filter_expr=None, order_by=())

        filter_expr: Expr | None = None
        if self._peek().kind != "ORDER":
            filter_expr = self._parse_or()

        order_clauses: list[OrderClause] = []
        if self._peek().kind == "ORDER":
            order_clauses = self._parse_order_by()

        if self._peek().kind != "EOF":
            tok = self._peek()
            raise JQLSyntaxError(
                f"Unexpected token {tok.value!r} at position {tok.pos}",
                tok.pos,
                tok.value,
            )

        return JQLQuery(filter_expr=filter_expr, order_by=tuple(order_clauses))

    def _parse_or(self) -> Expr:
        left = self._parse_and()
        while self._peek().kind == "OR":
            self._advance()
            right = self._parse_and()
            left = LogicalExpr("OR", left, right)
        return left

    def _parse_and(self) -> Expr:
        left = self._parse_not()
        while self._peek().kind == "AND":
            self._advance()
            right = self._parse_not()
            left = LogicalExpr("AND", left, right)
        return left

    def _parse_not(self) -> Expr:
        if self._peek().kind == "NOT":
            self._advance()
            return NotExpr(self._parse_not())
        return self._parse_primary()

    def _parse_primary(self) -> Expr:
        if self._peek().kind == "LPAREN":
            self._advance()
            expr = self._parse_or()
            self._expect("RPAREN", "')'")
            return expr
        return self._parse_comparison()

    def _parse_comparison(self) -> ComparisonExpr:
        field_tok = self._peek()
        if field_tok.kind not in {"IDENT", "STRING"}:
            raise JQLSyntaxError(
                f"Expected field name at position {field_tok.pos}, got {field_tok.value or field_tok.kind!r}",
                field_tok.pos,
                field_tok.value or field_tok.kind,
            )
        self._advance()
        field_name = field_tok.value

        op_tok = self._peek()
        if op_tok.kind == "OP":
            self._advance()
            val = self._parse_value()
            return ComparisonExpr(field_name, op_tok.value, val, field_tok.pos)

        if op_tok.kind == "IN":
            self._advance()
            values = self._parse_value_list()
            return ComparisonExpr(field_name, "IN", values, field_tok.pos)

        if op_tok.kind == "NOT" and self._peek(1).kind == "IN":
            self._advance()
            self._advance()
            values = self._parse_value_list()
            return ComparisonExpr(field_name, "NOT IN", values, field_tok.pos)

        if op_tok.kind == "IS":
            self._advance()
            if self._peek().kind == "NOT":
                self._advance()
                op = "IS NOT"
            else:
                op = "IS"
            val_tok = self._peek()
            if val_tok.kind not in {"EMPTY", "NULL"}:
                raise JQLSyntaxError(
                    f"Expected EMPTY or NULL after {op} at position {val_tok.pos}",
                    val_tok.pos,
                    val_tok.value or val_tok.kind,
                )
            self._advance()
            return ComparisonExpr(field_name, op, LiteralValue(None, "empty"), field_tok.pos)

        raise JQLSyntaxError(
            f"Expected operator (=, !=, <, <=, >, >=, ~, !~, IN, NOT IN, IS) after field {field_name!r} at position {op_tok.pos}",
            op_tok.pos,
            op_tok.value or op_tok.kind,
        )

    def _parse_value(self) -> LiteralValue:
        tok = self._peek()
        if tok.kind == "STRING":
            self._advance()
            return LiteralValue(tok.value, "string")
        if tok.kind == "NUMBER":
            self._advance()
            val: int | float = float(tok.value) if "." in tok.value else int(tok.value)
            return LiteralValue(val, "number")
        if tok.kind in {"EMPTY", "NULL"}:
            self._advance()
            return LiteralValue(None, "empty")
        if tok.kind == "IDENT":
            self._advance()
            # Check for JQL zero-arg function syntax like currentUser()
            if self._peek().kind == "LPAREN":
                self._advance()
                self._expect("RPAREN", "')'")
                return LiteralValue(tok.value, "func")
            return LiteralValue(tok.value, "ident")

        raise JQLSyntaxError(
            f"Expected value at position {tok.pos}, got {tok.value or tok.kind!r}",
            tok.pos,
            tok.value or tok.kind,
        )

    def _parse_value_list(self) -> tuple[LiteralValue, ...]:
        lparen = self._expect("LPAREN", "'('")
        if self._peek().kind == "RPAREN":
            raise JQLSyntaxError(
                f"Empty list in IN (...) expression at position {lparen.pos}",
                lparen.pos,
                ")",
            )
        items = [self._parse_value()]
        while self._peek().kind == "COMMA":
            self._advance()
            items.append(self._parse_value())
        self._expect("RPAREN", "')'")
        return tuple(items)

    def _parse_order_by(self) -> list[OrderClause]:
        self._expect("ORDER")
        self._expect("BY", "'BY'")
        clauses: list[OrderClause] = []
        while True:
            field_tok = self._peek()
            if field_tok.kind not in {"IDENT", "STRING"}:
                raise JQLSyntaxError(
                    f"Expected field name in ORDER BY at position {field_tok.pos}",
                    field_tok.pos,
                    field_tok.value or field_tok.kind,
                )
            self._advance()
            direction = "ASC"
            if self._peek().kind in {"ASC", "DESC"}:
                direction = self._advance().kind
            clauses.append(OrderClause(field_tok.value, direction, field_tok.pos))
            if self._peek().kind == "COMMA":
                self._advance()
                continue
            break
        return clauses


def parse_jql(query: str) -> JQLQuery:
    """Parse a JQL string into a structured JQLQuery AST."""
    tokens = tokenize(query)
    return _Parser(tokens).parse()


# --- Formatting / Normalization ---


def _format_literal(lit: LiteralValue) -> str:
    if lit.kind == "empty":
        return "EMPTY"
    if lit.kind == "number":
        return str(lit.value)
    if lit.kind == "func":
        return f"{lit.value}()"
    text = str(lit.value)
    if lit.kind == "string" or not re.fullmatch(r"[A-Za-z0-9_.\-@/+]+", text):
        escaped = text.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return text


def _format_expr(expr: Expr, parent_prec: int = 0) -> str:
    if isinstance(expr, ComparisonExpr):
        if expr.operator in {"IN", "NOT IN"} and isinstance(expr.operand, tuple):
            vals = ", ".join(_format_literal(v) for v in expr.operand)
            return f"{expr.field} {expr.operator} ({vals})"
        assert isinstance(expr.operand, LiteralValue)
        return f"{expr.field} {expr.operator} {_format_literal(expr.operand)}"
    if isinstance(expr, NotExpr):
        inner = _format_expr(expr.expr, parent_prec=3)
        if isinstance(expr.expr, LogicalExpr):
            return f"NOT ({inner})"
        return f"NOT {inner}"
    if isinstance(expr, LogicalExpr):
        prec = 2 if expr.operator == "AND" else 1
        left = _format_expr(expr.left, parent_prec=prec)
        right = _format_expr(expr.right, parent_prec=prec)
        rendered = f"{left} {expr.operator} {right}"
        if prec < parent_prec:
            return f"({rendered})"
        return rendered
    return ""


def format_jql(parsed: JQLQuery) -> str:
    """Render a parsed JQLQuery AST into normalized canonical JQL."""
    parts: list[str] = []
    if parsed.filter_expr is not None:
        parts.append(_format_expr(parsed.filter_expr))
    if parsed.order_by:
        order_str = ", ".join(f"{o.field} {o.direction}" for o in parsed.order_by)
        parts.append(f"ORDER BY {order_str}")
    return " ".join(parts)


# --- Validation ---


def canonical_field(name: str) -> str | None:
    """Resolve a JQL field name or alias to its canonical model attribute name."""
    return FIELD_ALIASES.get(name.strip().lower())


def _collect_ast_diagnostics(
    expr: Expr | None,
    fields_out: list[str],
    errors: list[dict[str, Any]],
    warnings: list[str],
    strict: bool,
) -> None:
    if expr is None:
        return
    if isinstance(expr, NotExpr):
        _collect_ast_diagnostics(expr.expr, fields_out, errors, warnings, strict)
        return
    if isinstance(expr, LogicalExpr):
        _collect_ast_diagnostics(expr.left, fields_out, errors, warnings, strict)
        _collect_ast_diagnostics(expr.right, fields_out, errors, warnings, strict)
        return

    canon = canonical_field(expr.field)
    if canon is None:
        msg = f"Unknown JQL field {expr.field!r}"
        if strict:
            errors.append({"message": msg, "position": expr.pos, "token": expr.field})
        else:
            warnings.append(msg)
        if expr.field not in fields_out:
            fields_out.append(expr.field)
        return

    if canon not in fields_out:
        fields_out.append(canon)

    # Check operator/field semantic compatibility
    if (
        expr.operator in {"~", "!~"}
        and canon not in TEXT_FIELDS
        and canon not in {"labels", "components"}
    ):
        warnings.append(
            f"Text search operator {expr.operator!r} used on non-text field {expr.field!r}"
        )

    if expr.operator in {"<", "<=", ">", ">="} and canon not in (
        DATE_FIELDS | NUMERIC_FIELDS | {"priority", "key"}
    ):
        warnings.append(f"Range operator {expr.operator!r} used on unordered field {expr.field!r}")

    if isinstance(expr.operand, LiteralValue) and expr.operand.kind == "func":
        fn = str(expr.operand.value).lower()
        if fn not in {"currentuser", "now", "startofday", "opensprints"}:
            warnings.append(f"Unrecognized JQL function {expr.operand.value}()")


def validate_jql(query: str, *, strict: bool = False) -> ValidationResult:
    """Validate JQL syntax and field/operator semantics."""
    stripped = query.strip()
    try:
        parsed = parse_jql(stripped)
    except JQLSyntaxError as exc:
        return ValidationResult(
            valid=False,
            query=query,
            errors=[exc.to_dict()],
            warnings=[],
            normalized_jql=None,
        )

    errors: list[dict[str, Any]] = []
    warnings: list[str] = []
    fields_referenced: list[str] = []

    _collect_ast_diagnostics(parsed.filter_expr, fields_referenced, errors, warnings, strict)

    order_meta: list[dict[str, str]] = []
    for clause in parsed.order_by:
        canon = canonical_field(clause.field)
        if canon is None:
            msg = f"Unknown ORDER BY field {clause.field!r}"
            if strict:
                errors.append({"message": msg, "position": clause.pos, "token": clause.field})
            else:
                warnings.append(msg)
        else:
            if canon not in fields_referenced:
                fields_referenced.append(canon)
            if canon not in ORDERABLE_FIELDS:
                warnings.append(f"Field {clause.field!r} is typically not orderable in Jira")
        order_meta.append({"field": clause.field, "direction": clause.direction})

    if not stripped:
        warnings.append("Empty JQL query matches all accessible issues")

    return ValidationResult(
        valid=len(errors) == 0,
        query=query,
        errors=errors,
        warnings=warnings,
        normalized_jql=format_jql(parsed) if not errors else None,
        fields_referenced=fields_referenced,
        has_order_by=len(parsed.order_by) > 0,
        order_by=order_meta,
    )


# --- Evaluator ---


def parse_timestamp(value: str, now: datetime | None = None) -> datetime | None:
    """Parse an ISO-8601 date/timestamp or JQL relative time expression (-7d, -24h, -2w)."""
    if not value:
        return None
    raw = value.strip()
    ref = now or datetime.now(timezone.utc)

    rel = _RELATIVE_TIME_RE.match(raw)
    if rel:
        amount = int(rel.group(1))
        unit = rel.group(2).lower()
        delta_map = {
            "m": timedelta(minutes=amount),
            "h": timedelta(hours=amount),
            "d": timedelta(days=amount),
            "w": timedelta(weeks=amount),
        }
        return ref + delta_map[unit]

    iso = raw.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _resolve_literal(lit: LiteralValue, current_user: str | None, now: datetime) -> Any:
    if lit.kind == "empty":
        return None
    if lit.kind == "func":
        fn = str(lit.value).lower()
        if fn == "currentuser":
            return current_user
        if fn == "now":
            return now.isoformat()
        if fn == "startofday":
            return now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        return str(lit.value)
    return lit.value


def _get_issue_field(issue: Issue, field_name: str) -> tuple[str, Any]:
    canon = canonical_field(field_name)
    if canon is None:
        return (field_name.lower(), None)
    if canon == "text":
        return ("text", f"{issue.summary}\n{issue.description}".strip())
    return (canon, getattr(issue, canon, None))


def _is_empty_value(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, str):
        return val.strip() == ""
    if isinstance(val, (list, tuple, set)):
        return len(val) == 0
    return False


def _compare_scalar(canon: str, issue_val: Any, op: str, target: Any, now: datetime) -> bool:
    # Handle EMPTY / NULL targets on = and !=
    if target is None:
        empty = _is_empty_value(issue_val)
        if op == "=":
            return empty
        if op == "!=":
            return not empty
        return False

    # List fields (labels, components)
    if canon in LIST_FIELDS:
        items = [str(x).lower() for x in (issue_val or [])]
        target_s = str(target).lower()
        if op == "=":
            return target_s in items
        if op == "!=":
            return target_s not in items
        if op == "~":
            return any(target_s in item for item in items)
        if op == "!~":
            return all(target_s not in item for item in items)
        return False

    if issue_val is None:
        return op in {"!=", "!~"}

    # Priority ordered comparison
    if canon == "priority" and op in {"<", "<=", ">", ">="}:
        lhs_rank = PRIORITY_RANK.get(str(issue_val).lower(), 0)
        rhs_rank = PRIORITY_RANK.get(str(target).lower(), 0)
        return _numeric_op(lhs_rank, op, rhs_rank)

    # Date ordered comparison
    if canon in DATE_FIELDS and op in {"<", "<=", ">", ">=", "=", "!="}:
        lhs_dt = parse_timestamp(str(issue_val), now=now)
        rhs_dt = parse_timestamp(str(target), now=now)
        if lhs_dt is not None and rhs_dt is not None:
            return _numeric_op(lhs_dt.timestamp(), op, rhs_dt.timestamp())

    # Numeric comparison
    if canon in NUMERIC_FIELDS:
        try:
            lhs_num = float(issue_val)
            rhs_num = float(target)
            return _numeric_op(lhs_num, op, rhs_num)
        except (TypeError, ValueError):
            return False

    # Issue key numeric suffix ordering (e.g. ENG-10 > ENG-2)
    if canon == "key" and op in {"<", "<=", ">", ">="}:
        lhs_key = _key_sort_tuple(str(issue_val))
        rhs_key = _key_sort_tuple(str(target))
        return _generic_order_op(lhs_key, op, rhs_key)

    lhs_str = str(issue_val).lower()
    rhs_str = str(target).lower()

    if op == "=":
        return lhs_str == rhs_str
    if op == "!=":
        return lhs_str != rhs_str
    if op == "~":
        return rhs_str in lhs_str
    if op == "!~":
        return rhs_str not in lhs_str
    if op in {"<", "<=", ">", ">="}:
        return _generic_order_op(lhs_str, op, rhs_str)
    return False


def _numeric_op(lhs: float, op: str, rhs: float) -> bool:
    if op == "=":
        return lhs == rhs
    if op == "!=":
        return lhs != rhs
    if op == "<":
        return lhs < rhs
    if op == "<=":
        return lhs <= rhs
    if op == ">":
        return lhs > rhs
    if op == ">=":
        return lhs >= rhs
    return False


def _generic_order_op(lhs: Any, op: str, rhs: Any) -> bool:
    if op == "<":
        return bool(lhs < rhs)
    if op == "<=":
        return bool(lhs <= rhs)
    if op == ">":
        return bool(lhs > rhs)
    if op == ">=":
        return bool(lhs >= rhs)
    return False


def _key_sort_tuple(key: str) -> tuple[str, int, str]:
    match = _ISSUE_KEY_RE.match(key.strip())
    if match:
        return (match.group(1).upper(), int(match.group(2)), key.upper())
    return (key.upper(), 0, key.upper())


def _eval_expr(expr: Expr, issue: Issue, current_user: str | None, now: datetime) -> bool:
    if isinstance(expr, NotExpr):
        return not _eval_expr(expr.expr, issue, current_user, now)
    if isinstance(expr, LogicalExpr):
        if expr.operator == "AND":
            return _eval_expr(expr.left, issue, current_user, now) and _eval_expr(
                expr.right, issue, current_user, now
            )
        return _eval_expr(expr.left, issue, current_user, now) or _eval_expr(
            expr.right, issue, current_user, now
        )

    canon, issue_val = _get_issue_field(issue, expr.field)

    if expr.operator == "IS":
        return _is_empty_value(issue_val)
    if expr.operator == "IS NOT":
        return not _is_empty_value(issue_val)

    if expr.operator in {"IN", "NOT IN"}:
        assert isinstance(expr.operand, tuple)
        resolved = [_resolve_literal(v, current_user, now) for v in expr.operand]
        matched = any(_compare_scalar(canon, issue_val, "=", item, now) for item in resolved)
        return matched if expr.operator == "IN" else not matched

    assert isinstance(expr.operand, LiteralValue)
    target = _resolve_literal(expr.operand, current_user, now)
    return _compare_scalar(canon, issue_val, expr.operator, target, now)


def _sort_value(issue: Issue, field_name: str, now: datetime) -> tuple[bool, Any]:
    """Return (is_missing, comparable_value) for stable ORDER BY sorting."""
    canon, raw = _get_issue_field(issue, field_name)
    if _is_empty_value(raw):
        return (True, "")

    if canon == "priority":
        return (False, PRIORITY_RANK.get(str(raw).lower(), 0))
    if canon == "key":
        return (False, _key_sort_tuple(str(raw)))
    if canon in DATE_FIELDS:
        dt = parse_timestamp(str(raw), now=now)
        return (False, dt.timestamp() if dt else 0.0)
    if canon in NUMERIC_FIELDS:
        try:
            return (False, float(raw))
        except (TypeError, ValueError):
            return (True, 0.0)
    return (False, str(raw).lower())


def _apply_order_by(
    issues: list[Issue], order_by: Sequence[OrderClause], now: datetime
) -> list[Issue]:
    result = list(issues)
    # Apply stable sorts from least-significant to most-significant ORDER BY clause
    for clause in reversed(order_by):
        present: list[Issue] = []
        missing: list[Issue] = []
        for issue in result:
            is_missing, _ = _sort_value(issue, clause.field, now)
            if is_missing:
                missing.append(issue)
            else:
                present.append(issue)
        reverse = clause.direction.upper() == "DESC"
        present.sort(key=lambda item: _sort_value(item, clause.field, now)[1], reverse=reverse)
        # Missing/null values always trail at the end in Jira ORDER BY
        result = present + missing
    return result


def evaluate_jql(
    query: str,
    issues: Iterable[Issue],
    *,
    current_user: str | None = None,
    now: datetime | None = None,
) -> list[Issue]:
    """Parse and evaluate a JQL query against a collection of Issue records."""
    parsed = parse_jql(query.strip())
    ref_now = now or datetime.now(timezone.utc)
    if parsed.filter_expr is None:
        matched = list(issues)
    else:
        matched = [
            issue
            for issue in issues
            if _eval_expr(parsed.filter_expr, issue, current_user, ref_now)
        ]

    if parsed.order_by:
        return _apply_order_by(matched, parsed.order_by, ref_now)
    return matched
