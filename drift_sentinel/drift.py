"""Schema drift: how today's file differs from its contract and from yesterday.

Two comparisons happen on every load:

* Against the contract. This decides the load. Each difference is labelled
  "safe" (the load can go ahead, maybe with a suggested ALTER TABLE) or
  "breaking" (the file is held back until a person decides).
* Against the previous loaded file. This never blocks anything. It is an
  early warning: a column that suddenly went mostly empty, or a type that
  moved, often shows up here a day before it breaks the contract.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from difflib import SequenceMatcher

from .contract import ColumnSpec, Contract
from .infer import ObservedColumn, ObservedSchema
from .snowflake_sql import add_column_sql, suggest_varchar_length, widen_varchar_sql

SAFE = "safe"
BREAKING = "breaking"
INFO = "info"

# observed (inferred) type -> contract types that can hold it without losing anything
FITS_INTO = {
    "integer": {"integer", "number", "string"},
    "number": {"number", "string"},
    "boolean": {"boolean", "string"},
    "date": {"date", "timestamp", "string"},
    "timestamp": {"timestamp", "string"},
    "string": {"string"},
}

RENAME_NAME_SIMILARITY = 0.6
RENAME_VALUE_OVERLAP = 0.5
NULL_SPIKE = 0.3


@dataclass(frozen=True)
class Change:
    kind: str        # added, removed, renamed, retyped, widened, reordered, duplicate, null_spike
    column: str
    severity: str    # safe, breaking, info
    detail: str
    sql: tuple[str, ...] = ()


@dataclass
class ContractDiff:
    changes: list[Change] = field(default_factory=list)
    # contract column name -> position in the file's header (None: column absent)
    positions: dict[str, int | None] = field(default_factory=dict)

    @property
    def breaking(self) -> list[Change]:
        return [c for c in self.changes if c.severity == BREAKING]

    @property
    def safe(self) -> list[Change]:
        return [c for c in self.changes if c.severity == SAFE]


def fits(observed_type: str, contract_type: str) -> bool:
    if observed_type == "unknown":  # every value empty: nothing to contradict the contract
        return True
    return contract_type in FITS_INTO.get(observed_type, set())


def name_similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, a.lower(), b.lower()).ratio()


def value_overlap(a: list[str], b: list[str]) -> float:
    left, right = set(a), set(b)
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def _rename_candidate(spec: ColumnSpec, extras: list[ObservedColumn],
                      previous: ObservedSchema | None) -> ObservedColumn | None:
    """Find the unexpected column that most looks like a missing contract column."""
    best, best_score = None, 0.0
    old_sample = []
    if previous is not None and previous.column(spec.name) is not None:
        old_sample = previous.column(spec.name).sample
    for col in extras:
        if not fits(col.inferred_type, spec.type):
            continue
        score = max(name_similarity(spec.name, col.name), value_overlap(old_sample, col.sample))
        if score >= RENAME_NAME_SIMILARITY and score > best_score:
            best, best_score = col, score
    return best


def compare_to_contract(observed: ObservedSchema, contract: Contract,
                        previous: ObservedSchema | None = None) -> ContractDiff:
    diff = ContractDiff()
    table = contract.table

    names = observed.names
    for name in sorted({n for n in names if names.count(n) > 1}):
        diff.changes.append(Change("duplicate", name, BREAKING,
                                   f"the header has {name} {names.count(name)} times, so values can't be told apart"))

    alias_map = contract.alias_map
    matched: dict[str, ObservedColumn] = {}
    extras: list[ObservedColumn] = []
    for col in observed.columns:
        if contract.has_column(col.name) and col.name not in matched:
            matched[col.name] = col
        elif col.name in alias_map and alias_map[col.name] not in matched:
            canonical = alias_map[col.name]
            matched[canonical] = col
            diff.changes.append(Change("renamed", canonical, SAFE,
                                       f"source now calls it {col.name}; the contract lists that as an alias, "
                                       f"so it loads into {canonical}"))
        elif col.name not in matched:
            extras.append(col)

    for spec in contract.columns:
        if spec.name in matched:
            continue
        candidate = _rename_candidate(spec, extras, previous)
        if candidate is not None:
            extras.remove(candidate)
            diff.changes.append(Change("renamed", spec.name, BREAKING,
                                       f"{spec.name} is missing and {candidate.name} looks like its new name; "
                                       f"add \"aliases\": [\"{candidate.name}\"] to the contract to accept it"))
        elif spec.nullable:
            diff.changes.append(Change("removed", spec.name, SAFE,
                                       f"{spec.name} is missing but optional, so it loads as empty"))
        else:
            diff.changes.append(Change("removed", spec.name, BREAKING,
                                       f"{spec.name} is required and missing from the file"))

    for col in extras:
        length = suggest_varchar_length(col.max_length) if col.inferred_type in ("string", "unknown") else None
        diff.changes.append(Change(
            "added", col.name, SAFE,
            f"new column {col.name} ({col.inferred_type}); it is kept out of the table until the contract adds it",
            (add_column_sql(table, col.name, col.inferred_type, length),),
        ))

    for spec in contract.columns:
        col = matched.get(spec.name)
        diff.positions[spec.name] = col.position if col else None
        if col is None:
            continue
        if not fits(col.inferred_type, spec.type):
            diff.changes.append(Change("retyped", spec.name, BREAKING,
                                       f"{spec.name} should be {spec.type} but the file's values look like "
                                       f"{col.inferred_type}; Snowflake can't change that type in place"))
        elif spec.type == "string" and spec.max_length and col.max_length > spec.max_length:
            new_length = suggest_varchar_length(col.max_length)
            diff.changes.append(Change("widened", spec.name, SAFE,
                                       f"longest {spec.name} is {col.max_length} characters, contract allows "
                                       f"{spec.max_length}; long rows are quarantined until the column is widened",
                                       (widen_varchar_sql(table, spec.name, new_length),)))

    order_in_file = [name for name in sorted(matched, key=lambda n: matched[n].position)]
    order_in_contract = [n for n in contract.names if n in matched]
    if order_in_file != order_in_contract:
        diff.changes.append(Change("reordered", "*", SAFE,
                                   "columns arrive in a different order; loading by name (not by position) "
                                   "keeps this harmless"))
    return diff


def compare_to_previous(previous: ObservedSchema, current: ObservedSchema) -> list[Change]:
    """Day-over-day drift. Informational only: it never blocks a load."""
    changes: list[Change] = []
    prev_names, cur_names = set(previous.names), set(current.names)
    gone = [c for c in previous.columns if c.name not in cur_names]
    new = [c for c in current.columns if c.name not in prev_names]

    for old in list(gone):
        best, best_score = None, 0.0
        for col in new:
            if col.inferred_type != old.inferred_type and "unknown" not in (col.inferred_type, old.inferred_type):
                continue
            score = max(name_similarity(old.name, col.name), value_overlap(old.sample, col.sample))
            if score >= RENAME_NAME_SIMILARITY and score > best_score:
                best, best_score = col, score
        if best is not None:
            gone.remove(old)
            new.remove(best)
            changes.append(Change("renamed", old.name, INFO, f"{old.name} looks renamed to {best.name} since the last load"))

    changes += [Change("removed", c.name, INFO, f"{c.name} was in the last load and is gone today") for c in gone]
    changes += [Change("added", c.name, INFO, f"{c.name} is new since the last load") for c in new]

    for col in current.columns:
        old = previous.column(col.name)
        if old is None:
            continue
        if "unknown" not in (old.inferred_type, col.inferred_type) and old.inferred_type != col.inferred_type:
            changes.append(Change("retyped", col.name, INFO,
                                  f"{col.name} looked like {old.inferred_type} last time and {col.inferred_type} today"))
        if col.null_rate - old.null_rate >= NULL_SPIKE:
            changes.append(Change("null_spike", col.name, INFO,
                                  f"{col.name} went from {old.null_rate:.0%} to {col.null_rate:.0%} empty"))

    common_prev = [n for n in previous.names if n in cur_names]
    common_cur = [n for n in current.names if n in prev_names]
    if common_prev != common_cur:
        changes.append(Change("reordered", "*", INFO, "column order changed since the last load"))
    return changes
