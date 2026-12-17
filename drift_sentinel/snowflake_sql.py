"""Snowflake SQL text for the warehouse side of a contract.

Nothing here connects to Snowflake. These helpers only write the statements
a data engineer would review and run: the table's CREATE TABLE, and the
ALTER TABLE statements that adopt a safe schema change.

Snowflake only lets ALTER COLUMN ... SET DATA TYPE make a VARCHAR longer or
a NUMBER wider, so those are the only in-place type changes suggested here.
Anything else (text to number, number to date) means a new column and a
backfill, which is why the checker calls it breaking.
"""

from __future__ import annotations

import re

from .contract import Contract

_PLAIN = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")

SNOWFLAKE_TYPES = {
    "integer": "NUMBER(38,0)",
    "number": "FLOAT",
    "boolean": "BOOLEAN",
    "date": "DATE",
    "timestamp": "TIMESTAMP_NTZ",
}


def quote_ident(name: str) -> str:
    """Leave plain names bare (Snowflake upper-cases them); quote anything else."""
    if _PLAIN.match(name):
        return name.upper()
    return '"' + name.replace('"', '""') + '"'


def suggest_varchar_length(observed: int) -> int:
    """Leave headroom: next power of two at or above the longest value, at least 16."""
    length = 16
    while length < observed:
        length *= 2
    return length


def snowflake_type(type_: str, max_length: int | None = None) -> str:
    if type_ in SNOWFLAKE_TYPES:
        return SNOWFLAKE_TYPES[type_]
    # strings and columns whose type could not be inferred (all empty)
    return f"VARCHAR({max_length})" if max_length else "VARCHAR"


def add_column_sql(table: str, column: str, type_: str, max_length: int | None = None) -> str:
    return f"ALTER TABLE {quote_ident(table)} ADD COLUMN {quote_ident(column)} {snowflake_type(type_, max_length)};"


def widen_varchar_sql(table: str, column: str, new_length: int) -> str:
    return (f"ALTER TABLE {quote_ident(table)} ALTER COLUMN {quote_ident(column)} "
            f"SET DATA TYPE VARCHAR({new_length});")


def create_table_sql(contract: Contract) -> str:
    lines = []
    for col in contract.columns:
        not_null = "" if col.nullable else " NOT NULL"
        lines.append(f"    {quote_ident(col.name)} {snowflake_type(col.type, col.max_length)}{not_null}")
    if contract.primary_key:
        keys = ", ".join(quote_ident(k) for k in contract.primary_key)
        lines.append(f"    PRIMARY KEY ({keys})")
    body = ",\n".join(lines)
    return f"CREATE TABLE IF NOT EXISTS {quote_ident(contract.table)} (\n{body}\n);"
