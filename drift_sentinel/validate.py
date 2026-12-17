"""Row-level rules: every row is checked against the contract before loading.

A row that breaks any rule is quarantined: kept aside with the reasons, so
nothing is lost and nothing bad reaches the table. Good rows still load.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from .contract import ColumnSpec, Contract
from .infer import is_null, parse_value


@dataclass
class Violation:
    rule: str      # wrong_width, required, type, allowed, range, pattern, max_length, duplicate_key
    column: str
    message: str


@dataclass
class QuarantinedRow:
    row_number: int            # 1-based data row number (the header is row 0)
    raw: list[str]
    violations: list[Violation]

    @property
    def reasons(self) -> list[str]:
        return [v.message for v in self.violations]


@dataclass
class ValidationResult:
    good: list[dict[str, Any]] = field(default_factory=list)
    quarantined: list[QuarantinedRow] = field(default_factory=list)

    @property
    def rule_counts(self) -> Counter:
        return Counter(v.rule for q in self.quarantined for v in q.violations)


def check_value(spec: ColumnSpec, raw: str | None) -> tuple[Any, list[Violation]]:
    """Return the typed value (None when empty) and any rules it breaks."""
    if is_null(raw):
        if spec.nullable:
            return None, []
        return None, [Violation("required", spec.name, f"{spec.name}: required value is empty")]
    try:
        value = parse_value(raw, spec.type)
    except ValueError as exc:
        return None, [Violation("type", spec.name, f"{spec.name}: {exc}")]

    problems: list[Violation] = []
    if spec.type == "string":
        value = value.strip()
        if spec.allowed is not None and value not in spec.allowed:
            problems.append(Violation("allowed", spec.name, f"{spec.name}: {value!r} is not one of {', '.join(spec.allowed)}"))
        if spec.max_length is not None and len(value) > spec.max_length:
            problems.append(Violation("max_length", spec.name,
                                      f"{spec.name}: {len(value)} characters, limit is {spec.max_length}"))
        if spec.pattern is not None and not re.fullmatch(spec.pattern, value):
            problems.append(Violation("pattern", spec.name, f"{spec.name}: {value!r} does not match {spec.pattern}"))
    if spec.type in ("integer", "number"):
        if spec.minimum is not None and value < spec.minimum:
            problems.append(Violation("range", spec.name, f"{spec.name}: {value} is below {spec.minimum}"))
        if spec.maximum is not None and value > spec.maximum:
            problems.append(Violation("range", spec.name, f"{spec.name}: {value} is above {spec.maximum}"))
    return value, problems


def validate_rows(header: list[str], rows: list[list[str]], contract: Contract,
                  positions: dict[str, int | None]) -> ValidationResult:
    result = ValidationResult()
    first_seen: dict[tuple, int] = {}
    for number, row in enumerate(rows, start=1):
        violations: list[Violation] = []
        if len(row) != len(header):
            violations.append(Violation("wrong_width", "*", f"row has {len(row)} fields, header has {len(header)}"))
            result.quarantined.append(QuarantinedRow(number, row, violations))
            continue
        values: dict[str, Any] = {}
        for spec in contract.columns:
            position = positions.get(spec.name)
            raw = row[position] if position is not None else None
            value, problems = check_value(spec, raw)
            values[spec.name] = value
            violations.extend(problems)
        if contract.primary_key and not violations:
            key = tuple(values[k] for k in contract.primary_key)
            if key in first_seen:
                violations.append(Violation("duplicate_key", ",".join(contract.primary_key),
                                            f"duplicate primary key {key} (first seen on row {first_seen[key]})"))
            else:
                first_seen[key] = number
        if violations:
            result.quarantined.append(QuarantinedRow(number, row, violations))
        else:
            result.good.append(values)
    return result


def freshness_age_days(good_rows: list[dict[str, Any]], column: str, run_date: date) -> int | None:
    """Days between the run date and the newest value in the freshness column."""
    newest = None
    for row in good_rows:
        value = row.get(column)
        if value is None:
            continue
        day = value.date() if isinstance(value, datetime) else value
        if newest is None or day > newest:
            newest = day
    if newest is None:
        return None
    return (run_date - newest).days
