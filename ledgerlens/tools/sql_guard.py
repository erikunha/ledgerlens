"""Validate model-generated PostgreSQL before granting access to payment views."""

from __future__ import annotations

import logging
import re

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

# sqlglot logs a warning when it falls back to "Command" (EXPLAIN, VACUUM...). For us that is just a case
# of "not a SELECT", so the warning is noise.
logging.getLogger("sqlglot").setLevel(logging.ERROR)

DIALECT = "postgres"
DEFAULT_MAX_ROWS = 50

# The seven readable tables. `events`, `projector_state` and every `pg_catalog` are left out on
# purpose: the agent sees the ledger's result, never the event log nor the PostgreSQL catalog.
ALLOWED_TABLES = frozenset(
    {"merchants", "customers", "transactions", "refunds", "chargebacks", "settlements", "fx_applied"}
)

# Pure aggregate, date, text and conversion functions. Nothing that reads a file, loads an extension or
# reveals the PostgreSQL version.
ALLOWED_FUNCTIONS = frozenset({
    "count", "sum", "avg", "min", "max", "string_agg", "date", "to_char",
    "date_trunc", "extract", "round", "abs", "coalesce", "nullif",
    "lower", "upper", "substr", "substring", "length", "cast", "trim",
})

# Nodes that are syntax (CASE, IF inside CASE, EXISTS) and not a function call: their children
# are checked on their own.
_SYNTAX_NODES = (exp.Case, exp.If, exp.Exists)

# Any of these anywhere in the tree means a write, a command or a schema change.
_FORBIDDEN_NODES = (
    exp.DML, exp.DDL, exp.Command, exp.Pragma, exp.Attach, exp.Detach, exp.Into, exp.Lock, exp.Dot, exp.Collate,
)

CAST_TYPES = frozenset({"INT", "INTEGER", "BIGINT", "DECIMAL", "NUMERIC", "REAL", "DOUBLE PRECISION",
                        "TEXT", "VARCHAR", "DATE", "TIMESTAMP", "TIMESTAMPTZ", "BOOLEAN"})

_CALL = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*\(")


class SqlRejected(ValueError):
    """The guard refused the query. `rule` says which rule, `str(error)` says what broke it."""

    def __init__(self, rule: str, message: str) -> None:
        super().__init__(message)
        self.rule = rule


def _function_name(node: exp.Func) -> str | None:
    """The function name as PostgreSQL would see it, or None if the node is not a call."""
    if isinstance(node, exp.Anonymous):
        return str(node.name).lower()
    # For the functions sqlglot knows, the name comes from the text it generates for PostgreSQL. That way the
    # check holds for what will actually run.
    match = _CALL.match(node.sql(dialect=DIALECT, comments=False))
    return match.group(1).lower() if match else None


def _check_tables(root: exp.Expression) -> None:
    # A CTE name can be cited as if it were a table; its body is checked like the rest.
    cte_names = {cte.alias_or_name.lower() for cte in root.find_all(exp.CTE)}
    for table in root.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            raise SqlRejected("table_not_allowed", "table functions (such as pragma_* or json_each) are not allowed")
        if table.db or table.catalog:
            qualified = table.sql(dialect=DIALECT)
            raise SqlRejected("table_not_allowed", f"schema-qualified table '{qualified}' is not allowed")
        name = table.name.lower()
        if name not in ALLOWED_TABLES and name not in cte_names:
            raise SqlRejected(
                "table_not_allowed",
                f"table '{table.name}' is not allowed; allowed tables: {', '.join(sorted(ALLOWED_TABLES))}",
            )


def _check_functions(root: exp.Expression) -> None:
    for node in root.find_all(exp.Func):
        if isinstance(node, _SYNTAX_NODES):
            continue
        name = _function_name(node)
        if name is not None and name not in ALLOWED_FUNCTIONS:
            raise SqlRejected(
                "function_not_allowed",
                f"function '{name}' is not allowed; allowed functions: {', '.join(sorted(ALLOWED_FUNCTIONS))}",
            )


def guard_sql(sql: str, *, max_rows: int = DEFAULT_MAX_ROWS) -> str:
    """Validates `sql` and returns the query ready to run, wrapped with `LIMIT max_rows`.

    Raises `SqlRejected` with the broken rule. `max_rows < 1` is the caller's error, not the model's,
    and raises `ValueError`.
    """
    if max_rows < 1:
        raise ValueError("max_rows must be at least 1")

    try:
        parsed = sqlglot.parse(sql, dialect=DIALECT)
    except SqlglotError as exc:
        raise SqlRejected("syntax", f"the SQL could not be parsed: {str(exc).splitlines()[0]}") from None

    # `SELECT 1; --` becomes [Select, Semicolon] and `SELECT 1;;` becomes [Select, None]: what is left after
    # the final semicolon is not a second statement.
    statements = [s for s in parsed if s is not None and not isinstance(s, exp.Semicolon)]
    if not statements:
        raise SqlRejected("empty", "the SQL is empty")
    if len(statements) > 1:
        raise SqlRejected("multiple_statements", "only one statement is allowed")

    root = statements[0]
    if not isinstance(root, (exp.Select, exp.SetOperation)) or root.find(*_FORBIDDEN_NODES) is not None:
        raise SqlRejected("not_select", "only a SELECT (or a UNION, INTERSECT or EXCEPT of SELECTs) is allowed")

    for cast_type in root.find_all(exp.DataType):
        if cast_type.sql(dialect=DIALECT).split("(")[0].upper() not in CAST_TYPES:
            raise SqlRejected("function_not_allowed", "unsupported conversion")
    _check_tables(root)
    _check_functions(root)

    # The SQL that runs is the one generated from the already checked tree, with no comments. There is no way for
    # the original text to say one thing to the guard and another to PostgreSQL.
    inner = root.sql(dialect=DIALECT, comments=False)
    return f"SELECT * FROM ({inner}) AS ledger_result LIMIT {int(max_rows)}"
