"""Parsing raw CSV text into typed values, and profiling what a file looks like.

A CSV file has no types: every cell is text. To compare a file with its
contract we first guess each column's type from its values (inference), and
we keep a small profile per column: how many values are empty, the longest
text, and a sample of values that later helps spot renamed columns.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from typing import Any

NULL_TOKENS = frozenset({"", "null", "NULL", "None"})
INFERENCE_ORDER = ("boolean", "integer", "number", "date", "timestamp", "string")
TRUE_WORDS = frozenset({"true", "yes"})
FALSE_WORDS = frozenset({"false", "no"})

_INT = re.compile(r"^[+-]?\d+$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})?$")
SAMPLE_SIZE = 50


def is_null(raw: str | None) -> bool:
    return raw is None or raw.strip() in NULL_TOKENS


def parse_value(raw: str, type_: str) -> Any:
    """Turn one cell into a Python value of the given type, or raise ValueError."""
    text = raw.strip()
    if type_ == "string":
        return raw
    if type_ == "integer":
        if not _INT.match(text):
            raise ValueError(f"{raw!r} is not a whole number")
        return int(text)
    if type_ == "number":
        try:
            value = float(text)
        except ValueError:
            raise ValueError(f"{raw!r} is not a number") from None
        if math.isnan(value) or math.isinf(value):
            raise ValueError(f"{raw!r} is not a finite number")
        return value
    if type_ == "boolean":
        lowered = text.lower()
        if lowered in TRUE_WORDS:
            return True
        if lowered in FALSE_WORDS:
            return False
        raise ValueError(f"{raw!r} is not true/false")
    if type_ == "date":
        if not _DATE.match(text):
            raise ValueError(f"{raw!r} is not a YYYY-MM-DD date")
        try:
            return date.fromisoformat(text)
        except ValueError:
            raise ValueError(f"{raw!r} is not a real calendar date") from None
    if type_ == "timestamp":
        if not _TIMESTAMP.match(text):
            raise ValueError(f"{raw!r} is not an ISO timestamp")
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            raise ValueError(f"{raw!r} is not a real timestamp") from None
    raise ValueError(f"unknown type {type_!r}")


def conforms(raw: str, type_: str) -> bool:
    try:
        parse_value(raw, type_)
    except ValueError:
        return False
    return True


def infer_type(values: list[str], tolerance: float = 0.9) -> str:
    """Pick the most specific type that at least `tolerance` of the non-empty values fit.

    The tolerance matters: one bad cell in a whole-number column should be
    reported as one bad row, not as "the column became text".
    Returns "unknown" when every value is empty.
    """
    present = [v for v in values if not is_null(v)]
    if not present:
        return "unknown"
    for type_ in INFERENCE_ORDER:
        fitting = sum(1 for v in present if conforms(v, type_))
        if fitting / len(present) >= tolerance:
            return type_
    return "string"


@dataclass
class ObservedColumn:
    name: str
    position: int
    inferred_type: str
    null_count: int
    value_count: int
    max_length: int
    sample: list[str] = field(default_factory=list)

    @property
    def null_rate(self) -> float:
        return self.null_count / self.value_count if self.value_count else 0.0


@dataclass
class ObservedSchema:
    columns: list[ObservedColumn]
    row_count: int

    @property
    def names(self) -> list[str]:
        return [c.name for c in self.columns]

    def column(self, name: str) -> ObservedColumn | None:
        for col in self.columns:
            if col.name == name:
                return col
        return None

    def to_dict(self) -> dict[str, Any]:
        return {"row_count": self.row_count, "columns": [asdict(c) for c in self.columns]}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ObservedSchema":
        return cls(columns=[ObservedColumn(**c) for c in data["columns"]], row_count=data["row_count"])


def profile(header: list[str], rows: list[list[str]], tolerance: float = 0.9) -> ObservedSchema:
    """Describe every column of a parsed CSV: inferred type, empties, longest value, sample."""
    columns = []
    for position, name in enumerate(header):
        values = [row[position] if position < len(row) else "" for row in rows]
        present = [v for v in values if not is_null(v)]
        sample = sorted(set(v.strip() for v in present))[:SAMPLE_SIZE]
        columns.append(ObservedColumn(
            name=name.strip(),
            position=position,
            inferred_type=infer_type(values, tolerance),
            null_count=len(values) - len(present),
            value_count=len(values),
            max_length=max((len(v) for v in present), default=0),
            sample=sample,
        ))
    return ObservedSchema(columns=columns, row_count=len(rows))
