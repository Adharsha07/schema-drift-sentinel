"""Data contracts: what a daily file for one table is promised to look like.

A contract is a small JSON document. It lists every column with its type,
whether it may be empty, and the rules its values must follow. It also says
which columns form the primary key, how fresh the data must be, and how many
bad rows a file may carry before the whole file is held back.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

TYPES = ("integer", "number", "string", "boolean", "date", "timestamp")
IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class ContractError(ValueError):
    """Raised when a contract document itself is wrong."""


@dataclass(frozen=True)
class ColumnSpec:
    name: str
    type: str
    nullable: bool = True
    max_length: int | None = None
    allowed: tuple[str, ...] | None = None
    minimum: float | None = None
    maximum: float | None = None
    pattern: str | None = None
    aliases: tuple[str, ...] = ()
    description: str = ""


@dataclass(frozen=True)
class Freshness:
    column: str
    max_age_days: int


@dataclass(frozen=True)
class Contract:
    table: str
    version: int
    columns: tuple[ColumnSpec, ...]
    primary_key: tuple[str, ...] = ()
    freshness: Freshness | None = None
    max_quarantine_rate: float = 0.2
    owner: str = ""
    _by_name: dict[str, ColumnSpec] = field(default_factory=dict, compare=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_by_name", {c.name: c for c in self.columns})

    @property
    def names(self) -> list[str]:
        return [c.name for c in self.columns]

    def column(self, name: str) -> ColumnSpec:
        return self._by_name[name]

    def has_column(self, name: str) -> bool:
        return name in self._by_name

    @property
    def alias_map(self) -> dict[str, str]:
        """Old or alternative source names mapped to the contract's own name."""
        return {alias: c.name for c in self.columns for alias in c.aliases}


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ContractError(message)


def _parse_column(raw: Any, index: int) -> ColumnSpec:
    _require(isinstance(raw, dict), f"columns[{index}] must be an object")
    name = raw.get("name")
    _require(isinstance(name, str) and bool(IDENTIFIER.match(name)),
             f"columns[{index}]: name must be a plain identifier, got {name!r}")
    ctype = raw.get("type")
    _require(ctype in TYPES, f"column {name}: type must be one of {', '.join(TYPES)}, got {ctype!r}")

    max_length = raw.get("max_length")
    if max_length is not None:
        _require(ctype == "string", f"column {name}: max_length only applies to strings")
        _require(isinstance(max_length, int) and max_length > 0,
                 f"column {name}: max_length must be a positive integer")

    allowed = raw.get("allowed")
    if allowed is not None:
        _require(isinstance(allowed, list) and allowed and all(isinstance(v, str) for v in allowed),
                 f"column {name}: allowed must be a non-empty list of strings")
        allowed = tuple(allowed)

    minimum, maximum = raw.get("minimum"), raw.get("maximum")
    for label, value in (("minimum", minimum), ("maximum", maximum)):
        if value is not None:
            _require(ctype in ("integer", "number"), f"column {name}: {label} only applies to numbers")
            _require(isinstance(value, (int, float)) and not isinstance(value, bool),
                     f"column {name}: {label} must be a number")
    if minimum is not None and maximum is not None:
        _require(minimum <= maximum, f"column {name}: minimum is larger than maximum")

    pattern = raw.get("pattern")
    if pattern is not None:
        _require(ctype == "string", f"column {name}: pattern only applies to strings")
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ContractError(f"column {name}: bad pattern ({exc})") from exc

    aliases = raw.get("aliases", [])
    _require(isinstance(aliases, list) and all(isinstance(a, str) and IDENTIFIER.match(a) for a in aliases),
             f"column {name}: aliases must be a list of plain identifiers")

    nullable = raw.get("nullable", True)
    _require(isinstance(nullable, bool), f"column {name}: nullable must be true or false")

    return ColumnSpec(
        name=name, type=ctype, nullable=nullable, max_length=max_length, allowed=allowed,
        minimum=minimum, maximum=maximum, pattern=pattern, aliases=tuple(aliases),
        description=str(raw.get("description", "")),
    )


def parse_contract(data: Any) -> Contract:
    """Build a Contract from a parsed JSON document, checking every rule."""
    _require(isinstance(data, dict), "contract must be a JSON object")
    table = data.get("table")
    _require(isinstance(table, str) and bool(IDENTIFIER.match(table)),
             f"table must be a plain identifier, got {table!r}")
    version = data.get("version", 1)
    _require(isinstance(version, int) and version >= 1, "version must be a positive integer")

    raw_columns = data.get("columns")
    _require(isinstance(raw_columns, list) and raw_columns, "columns must be a non-empty list")
    columns = tuple(_parse_column(c, i) for i, c in enumerate(raw_columns))

    names = [c.name for c in columns]
    dupes = sorted({n for n in names if names.count(n) > 1})
    _require(not dupes, f"duplicate column names: {', '.join(dupes)}")

    seen_aliases: set[str] = set()
    for col in columns:
        for alias in col.aliases:
            _require(alias not in names, f"alias {alias} of {col.name} is already a column name")
            _require(alias not in seen_aliases, f"alias {alias} is used twice")
            seen_aliases.add(alias)

    by_name = {c.name: c for c in columns}
    primary_key = data.get("primary_key", [])
    _require(isinstance(primary_key, list), "primary_key must be a list")
    for key in primary_key:
        _require(key in by_name, f"primary key column {key} is not in columns")
        _require(not by_name[key].nullable, f"primary key column {key} must have nullable: false")

    freshness = None
    raw_fresh = data.get("freshness")
    if raw_fresh is not None:
        _require(isinstance(raw_fresh, dict), "freshness must be an object")
        fcol = raw_fresh.get("column")
        _require(fcol in by_name, f"freshness column {fcol!r} is not in columns")
        _require(by_name[fcol].type in ("date", "timestamp"), "freshness column must be a date or timestamp")
        age = raw_fresh.get("max_age_days")
        _require(isinstance(age, int) and age >= 0, "freshness.max_age_days must be a whole number >= 0")
        freshness = Freshness(column=fcol, max_age_days=age)

    rate = data.get("max_quarantine_rate", 0.2)
    _require(isinstance(rate, (int, float)) and 0 <= rate <= 1, "max_quarantine_rate must be between 0 and 1")

    return Contract(
        table=table, version=version, columns=columns, primary_key=tuple(primary_key),
        freshness=freshness, max_quarantine_rate=float(rate), owner=str(data.get("owner", "")),
    )


def load_contract(path: str | Path) -> Contract:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ContractError(f"{path}: not valid JSON ({exc})") from exc
    return parse_contract(data)
