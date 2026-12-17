"""One load, end to end: read the file, check it, decide, write, report.

The decision is simple on purpose:

1. Same file already loaded?            -> SKIPPED_DUPLICATE (re-runs are harmless)
2. Any breaking schema change?          -> BLOCKED (nothing loads, a person decides)
3. Data too old, or too many bad rows?  -> BLOCKED
4. Otherwise                            -> good rows load, bad rows go to quarantine
"""

from __future__ import annotations

import csv
import hashlib
import io
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

from .contract import Contract
from .drift import Change, compare_to_contract, compare_to_previous
from .infer import ObservedSchema, profile
from .validate import QuarantinedRow, freshness_age_days, validate_rows
from .warehouse import Warehouse

LOADED = "LOADED"
LOADED_WITH_QUARANTINE = "LOADED_WITH_QUARANTINE"
BLOCKED = "BLOCKED"
SKIPPED_DUPLICATE = "SKIPPED_DUPLICATE"


@dataclass
class RunResult:
    run_id: str
    table: str
    file_name: str
    run_date: date
    contract_version: int
    status: str
    file_sha256: str = ""
    rows_in: int = 0
    rows_loaded: int = 0
    rows_quarantined: int = 0
    contract_changes: list[Change] = field(default_factory=list)
    previous_changes: list[Change] = field(default_factory=list)
    file_issues: list[str] = field(default_factory=list)
    quarantined: list[QuarantinedRow] = field(default_factory=list)
    rule_counts: dict[str, int] = field(default_factory=dict)
    freshness_age_days: int | None = None
    dry_run: bool = False

    @property
    def breaking(self) -> list[Change]:
        return [c for c in self.contract_changes if c.severity == "breaking"]

    @property
    def suggested_sql(self) -> list[str]:
        return [stmt for c in self.contract_changes if c.severity == "safe" for stmt in c.sql]


def read_csv(content: bytes) -> tuple[list[str], list[list[str]]]:
    text = content.decode("utf-8-sig")
    reader = csv.reader(io.StringIO(text, newline=""))
    rows = [row for row in reader if row and any(cell.strip() for cell in row)]
    if not rows:
        return [], []
    return [h.strip() for h in rows[0]], rows[1:]


def run_date_from_name(path: Path) -> date | None:
    """Daily files are named like orders_2026-12-15.csv; take the date from the name."""
    stem = path.stem
    for start in range(len(stem) - 9):
        piece = stem[start:start + 10]
        try:
            return date.fromisoformat(piece)
        except ValueError:
            continue
    return None


def run_load(contract: Contract, csv_path: str | Path, warehouse: Warehouse,
             run_date: date | None = None, dry_run: bool = False) -> RunResult:
    path = Path(csv_path)
    content = path.read_bytes()
    sha = hashlib.sha256(content).hexdigest()
    run_date = run_date or run_date_from_name(path) or date.today()
    run_id = f"{contract.table}:{run_date.isoformat()}:{sha[:12]}"
    result = RunResult(run_id=run_id, table=contract.table, file_name=path.name, run_date=run_date,
                       contract_version=contract.version, status=BLOCKED, file_sha256=sha,
                       dry_run=dry_run)

    if warehouse.find_loaded_run(contract.table, sha):
        result.status = SKIPPED_DUPLICATE
        result.file_issues.append("this exact file was already loaded; nothing to do")
        return result

    header, rows = read_csv(content)
    result.rows_in = len(rows)
    observed = profile(header, rows)
    if not header:
        result.file_issues.append("the file is empty")
        _commit(warehouse, contract, result, observed, [], dry_run)
        return result

    previous = warehouse.previous_snapshot(contract.table, run_date)
    diff = compare_to_contract(observed, contract, previous)
    result.contract_changes = diff.changes
    if previous is not None:
        result.previous_changes = compare_to_previous(previous, observed)

    if diff.breaking:
        result.file_issues.append(f"{len(diff.breaking)} breaking schema change(s): the file is held back")
        _commit(warehouse, contract, result, observed, [], dry_run)
        return result

    checked = validate_rows(header, rows, contract, diff.positions)
    result.quarantined = checked.quarantined
    result.rows_quarantined = len(checked.quarantined)
    result.rule_counts = dict(checked.rule_counts)

    if contract.freshness is not None:
        age = freshness_age_days(checked.good, contract.freshness.column, run_date)
        result.freshness_age_days = age
        if age is None:
            result.file_issues.append(f"no usable {contract.freshness.column} values to judge freshness")
        elif age > contract.freshness.max_age_days:
            result.file_issues.append(
                f"newest {contract.freshness.column} is {age} days old; the contract allows "
                f"{contract.freshness.max_age_days}")

    rate = result.rows_quarantined / result.rows_in if result.rows_in else 0.0
    if rate > contract.max_quarantine_rate:
        result.file_issues.append(
            f"{rate:.0%} of rows failed checks; the contract allows {contract.max_quarantine_rate:.0%}")

    if result.file_issues:
        result.status = BLOCKED
        result.quarantined = []  # a blocked file is held whole, not split
        result.rows_quarantined = 0
        _commit(warehouse, contract, result, observed, [], dry_run)
        return result

    result.status = LOADED_WITH_QUARANTINE if checked.quarantined else LOADED
    result.rows_loaded = len(checked.good)
    _commit(warehouse, contract, result, observed, checked.good, dry_run)
    return result


def _commit(warehouse: Warehouse, contract: Contract, result: RunResult, observed: ObservedSchema,
            good_rows: list[dict], dry_run: bool) -> None:
    if dry_run:
        return
    run = {
        "run_id": result.run_id,
        "table_name": result.table,
        "file_name": result.file_name,
        "file_sha256": result.file_sha256,
        "run_date": result.run_date.isoformat(),
        "contract_version": result.contract_version,
        "status": result.status,
        "rows_in": result.rows_in,
        "rows_loaded": result.rows_loaded,
        "rows_quarantined": result.rows_quarantined,
        "breaking_changes": len(result.breaking),
        "safe_changes": sum(1 for c in result.contract_changes if c.severity == "safe"),
        "loaded_at": datetime.now(timezone.utc).isoformat(),
    }
    warehouse.commit_run(contract=contract, run=run, snapshot=observed,
                         good_rows=good_rows, quarantined=result.quarantined)
