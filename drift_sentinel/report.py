"""Run reports: one JSON file for machines, one Markdown file for people."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .pipeline import RunResult

MAX_ROWS_IN_REPORT = 20


def _cell(text: str) -> str:
    """Keep table cells on one line and stop a stray | from splitting the row."""
    return text.replace("|", "\\|").replace("\n", " ")


def to_dict(result: RunResult) -> dict[str, Any]:
    return {
        "run_id": result.run_id,
        "table": result.table,
        "file": result.file_name,
        "run_date": result.run_date.isoformat(),
        "contract_version": result.contract_version,
        "status": result.status,
        "dry_run": result.dry_run,
        "rows": {"in": result.rows_in, "loaded": result.rows_loaded, "quarantined": result.rows_quarantined},
        "freshness_age_days": result.freshness_age_days,
        "file_issues": result.file_issues,
        "contract_changes": [asdict(c) for c in result.contract_changes],
        "changes_since_last_load": [asdict(c) for c in result.previous_changes],
        "violations_by_rule": dict(sorted(result.rule_counts.items())),
        "quarantined_rows": [
            {"row": q.row_number, "raw": q.raw, "reasons": q.reasons}
            for q in result.quarantined[:MAX_ROWS_IN_REPORT]
        ],
        "suggested_snowflake_sql": result.suggested_sql,
    }


def to_markdown(result: RunResult) -> str:
    lines = [
        f"# Load report: {result.table} for {result.run_date.isoformat()}",
        "",
        f"**Status:** {result.status}{' (dry run)' if result.dry_run else ''}  ",
        f"**File:** {result.file_name}  ",
        f"**Contract version:** {result.contract_version}  ",
        f"**Rows:** {result.rows_in} in, {result.rows_loaded} loaded, {result.rows_quarantined} quarantined",
        "",
    ]
    if result.file_issues:
        lines += ["## Why the file was held back" if result.status == "BLOCKED" else "## Notes", ""]
        lines += [f"- {issue}" for issue in result.file_issues] + [""]
    if result.contract_changes:
        lines += ["## Changes against the contract", "", "| Severity | Change | Column | What it means |",
                  "|---|---|---|---|"]
        order = {"breaking": 0, "safe": 1, "info": 2}
        for c in sorted(result.contract_changes, key=lambda c: order.get(c.severity, 3)):
            lines.append(f"| {c.severity} | {c.kind} | {c.column} | {_cell(c.detail)} |")
        lines.append("")
    if result.previous_changes:
        lines += ["## Changes since the last load (early warning)", ""]
        lines += [f"- {c.kind}: {c.detail}" for c in result.previous_changes] + [""]
    if result.rule_counts:
        lines += ["## Quarantined rows by rule", ""]
        lines += [f"- {rule}: {n}" for rule, n in sorted(result.rule_counts.items())] + [""]
        lines += ["| Row | Reasons |", "|---|---|"]
        for q in result.quarantined[:MAX_ROWS_IN_REPORT]:
            lines.append(f"| {q.row_number} | {_cell('; '.join(q.reasons))} |")
        lines.append("")
    if result.suggested_sql:
        lines += ["## Suggested Snowflake SQL (review before running)", "", "```sql"]
        lines += result.suggested_sql + ["```", ""]
    return "\n".join(lines)


def write_reports(result: RunResult, out_dir: str | Path) -> tuple[Path, Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stem = f"{result.table}_{result.run_date.isoformat()}"
    json_path, md_path = out / f"{stem}.json", out / f"{stem}.md"
    json_path.write_text(json.dumps(to_dict(result), indent=2) + "\n", encoding="utf-8")
    md_path.write_text(to_markdown(result), encoding="utf-8")
    return json_path, md_path
