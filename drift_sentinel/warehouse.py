"""A tiny local warehouse on SQLite, standing in for Snowflake.

Besides the target table it keeps three bookkeeping tables:

* _load_runs: one row per file we were asked to load, with its outcome.
* _schema_snapshots: the profile of every file, used for day-over-day drift.
* _quarantine: every rejected row, its raw text and the reasons.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .contract import Contract
from .infer import ObservedSchema
from .validate import QuarantinedRow

SQLITE_TYPES = {
    "integer": "INTEGER",
    "number": "REAL",
    "string": "TEXT",
    "boolean": "INTEGER",
    "date": "TEXT",
    "timestamp": "TEXT",
}
LOADED_STATUSES = ("LOADED", "LOADED_WITH_QUARANTINE")

META_DDL = """
CREATE TABLE IF NOT EXISTS _load_runs (
    run_id TEXT PRIMARY KEY,
    table_name TEXT NOT NULL,
    file_name TEXT NOT NULL,
    file_sha256 TEXT NOT NULL,
    run_date TEXT NOT NULL,
    contract_version INTEGER NOT NULL,
    status TEXT NOT NULL,
    rows_in INTEGER NOT NULL,
    rows_loaded INTEGER NOT NULL,
    rows_quarantined INTEGER NOT NULL,
    breaking_changes INTEGER NOT NULL,
    safe_changes INTEGER NOT NULL,
    loaded_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS _schema_snapshots (
    run_id TEXT PRIMARY KEY,
    table_name TEXT NOT NULL,
    run_date TEXT NOT NULL,
    schema_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS _quarantine (
    run_id TEXT NOT NULL,
    table_name TEXT NOT NULL,
    row_number INTEGER NOT NULL,
    raw_json TEXT NOT NULL,
    reasons_json TEXT NOT NULL,
    PRIMARY KEY (run_id, row_number)
);
"""


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def to_sqlite(value: Any) -> Any:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


class Warehouse:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self.conn = sqlite3.connect(str(path))
        self.conn.executescript(META_DDL)

    def close(self) -> None:
        self.conn.close()

    # --- bookkeeping -------------------------------------------------------
    def find_loaded_run(self, table: str, sha256: str) -> str | None:
        placeholders = ",".join("?" for _ in LOADED_STATUSES)
        row = self.conn.execute(
            f"SELECT run_id FROM _load_runs WHERE table_name = ? AND file_sha256 = ? AND status IN ({placeholders})",
            (table, sha256, *LOADED_STATUSES),
        ).fetchone()
        return row[0] if row else None

    def previous_snapshot(self, table: str, run_date: date) -> ObservedSchema | None:
        """Profile of the most recent file that actually loaded before this run date."""
        placeholders = ",".join("?" for _ in LOADED_STATUSES)
        row = self.conn.execute(
            f"""SELECT s.schema_json FROM _schema_snapshots s
                JOIN _load_runs r ON r.run_id = s.run_id
                WHERE s.table_name = ? AND s.run_date < ? AND r.status IN ({placeholders})
                ORDER BY s.run_date DESC, r.loaded_at DESC LIMIT 1""",
            (table, run_date.isoformat(), *LOADED_STATUSES),
        ).fetchone()
        return ObservedSchema.from_dict(json.loads(row[0])) if row else None

    def runs(self, table: str) -> list[dict[str, Any]]:
        cur = self.conn.execute(
            "SELECT * FROM _load_runs WHERE table_name = ? ORDER BY run_date, loaded_at", (table,))
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    # --- target table ------------------------------------------------------
    def table_columns(self, table: str) -> list[str]:
        return [r[1] for r in self.conn.execute(f"PRAGMA table_info({_quote(table)})")]

    def ensure_table(self, contract: Contract) -> None:
        """Create the table, or add columns a newer contract version introduced."""
        existing = self.table_columns(contract.table)
        if not existing:
            cols = [f"{_quote(c.name)} {SQLITE_TYPES[c.type]}" for c in contract.columns]
            cols.append('"_run_id" TEXT NOT NULL')
            if contract.primary_key:
                cols.append("PRIMARY KEY (" + ", ".join(_quote(k) for k in contract.primary_key) + ")")
            self.conn.execute(f"CREATE TABLE {_quote(contract.table)} ({', '.join(cols)})")
            return
        for col in contract.columns:
            if col.name not in existing:
                self.conn.execute(
                    f"ALTER TABLE {_quote(contract.table)} ADD COLUMN {_quote(col.name)} {SQLITE_TYPES[col.type]}")

    def count(self, table: str) -> int:
        return self.conn.execute(f"SELECT COUNT(*) FROM {_quote(table)}").fetchone()[0]

    # --- one load, written in a single transaction ---------------------------
    def commit_run(self, *, contract: Contract, run: dict[str, Any], snapshot: ObservedSchema,
                   good_rows: list[dict[str, Any]], quarantined: list[QuarantinedRow]) -> None:
        with self.conn:  # commits on success, rolls everything back on error
            if run["status"] in LOADED_STATUSES:
                self.ensure_table(contract)
                names = contract.names + ["_run_id"]
                sql = (f"INSERT OR REPLACE INTO {_quote(contract.table)} "
                       f"({', '.join(_quote(n) for n in names)}) VALUES ({', '.join('?' for _ in names)})")
                self.conn.executemany(
                    sql, [[to_sqlite(r[n]) for n in contract.names] + [run["run_id"]] for r in good_rows])
                self.conn.executemany(
                    "INSERT OR REPLACE INTO _quarantine VALUES (?, ?, ?, ?, ?)",
                    [(run["run_id"], contract.table, q.row_number, json.dumps(q.raw), json.dumps(q.reasons))
                     for q in quarantined])
            self.conn.execute(
                "INSERT OR REPLACE INTO _schema_snapshots VALUES (?, ?, ?, ?)",
                (run["run_id"], contract.table, run["run_date"], json.dumps(snapshot.to_dict())))
            self.conn.execute(
                """INSERT OR REPLACE INTO _load_runs VALUES
                   (:run_id, :table_name, :file_name, :file_sha256, :run_date, :contract_version, :status,
                    :rows_in, :rows_loaded, :rows_quarantined, :breaking_changes, :safe_changes, :loaded_at)""",
                run)
