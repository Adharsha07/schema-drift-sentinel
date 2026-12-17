"""Command line: `drift-sentinel run | check | demo | ddl | history`."""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

from .contract import ContractError, load_contract
from .pipeline import BLOCKED, run_load
from .report import write_reports
from .snowflake_sql import create_table_sql
from .warehouse import Warehouse

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_CONTRACT = ROOT / "contracts" / "orders.contract.json"
EXAMPLE_FILES = ROOT / "examples" / "orders"


def _summary(result) -> str:
    breaking = len(result.breaking)
    safe = sum(1 for c in result.contract_changes if c.severity == "safe")
    return (f"{result.file_name:<24} {result.status:<23} in={result.rows_in:<3} loaded={result.rows_loaded:<3} "
            f"quarantined={result.rows_quarantined:<3} breaking={breaking} safe={safe}")


def cmd_run(args: argparse.Namespace, dry_run: bool = False) -> int:
    contract = load_contract(args.contract)
    warehouse = Warehouse(args.db)
    try:
        run_date = date.fromisoformat(args.run_date) if args.run_date else None
        result = run_load(contract, args.file, warehouse, run_date=run_date, dry_run=dry_run)
    finally:
        warehouse.close()
    print(_summary(result))
    for issue in result.file_issues:
        print(f"  - {issue}")
    if args.reports:
        json_path, md_path = write_reports(result, args.reports)
        print(f"  report: {md_path}")
    return 2 if result.status == BLOCKED else 0


def cmd_demo(args: argparse.Namespace) -> int:
    contract = load_contract(EXAMPLE_CONTRACT)
    warehouse = Warehouse(args.db)
    try:
        for path in sorted(EXAMPLE_FILES.glob("*.csv")):
            result = run_load(contract, path, warehouse)
            print(_summary(result))
            for change in result.contract_changes:
                print(f"    [{change.severity}] {change.kind} {change.column}: {change.detail}")
            for issue in result.file_issues:
                print(f"    ! {issue}")
            for stmt in result.suggested_sql:
                print(f"    sql> {stmt}")
            if args.reports:
                write_reports(result, args.reports)
        print(f"\nrows in {contract.table}: {warehouse.count(contract.table)}")
    finally:
        warehouse.close()
    return 0


def cmd_ddl(args: argparse.Namespace) -> int:
    print(create_table_sql(load_contract(args.contract)))
    return 0


def cmd_history(args: argparse.Namespace) -> int:
    warehouse = Warehouse(args.db)
    try:
        for run in warehouse.runs(args.table):
            print(f"{run['run_date']}  {run['status']:<23} {run['file_name']:<24} "
                  f"loaded={run['rows_loaded']} quarantined={run['rows_quarantined']} "
                  f"breaking={run['breaking_changes']}")
    finally:
        warehouse.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="drift-sentinel",
                                     description="Check daily files against a data contract before loading them.")
    sub = parser.add_subparsers(dest="command", required=True)

    for name, help_text in (("run", "check a file and load it"), ("check", "check a file without loading (dry run)")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--contract", required=True)
        p.add_argument("--file", required=True)
        p.add_argument("--db", default="warehouse.db")
        p.add_argument("--run-date", help="YYYY-MM-DD; defaults to the date in the file name, then today")
        p.add_argument("--reports", help="folder for the JSON and Markdown run reports")

    p = sub.add_parser("demo", help="load the five example days into a fresh database")
    p.add_argument("--db", default=":memory:")
    p.add_argument("--reports")

    p = sub.add_parser("ddl", help="print the Snowflake CREATE TABLE for a contract")
    p.add_argument("--contract", required=True)

    p = sub.add_parser("history", help="list past loads for a table")
    p.add_argument("--db", default="warehouse.db")
    p.add_argument("--table", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "run":
            return cmd_run(args)
        if args.command == "check":
            return cmd_run(args, dry_run=True)
        if args.command == "demo":
            return cmd_demo(args)
        if args.command == "ddl":
            return cmd_ddl(args)
        return cmd_history(args)
    except ContractError as exc:
        print(f"contract error: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
