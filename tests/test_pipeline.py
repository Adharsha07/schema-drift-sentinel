import json
from datetime import date

from drift_sentinel.contract import parse_contract
from drift_sentinel.pipeline import (BLOCKED, LOADED, LOADED_WITH_QUARANTINE, SKIPPED_DUPLICATE, run_date_from_name,
                                     run_load)
from tests.conftest import EXAMPLES

GOOD = "order_id,customer_id,order_date,status,amount,note\n1,C1,2026-12-15,placed,9.5,\n2,C2,2026-12-15,shipped,3,hi\n"


def test_clean_file_loads(contract, warehouse, write_csv):
    result = run_load(contract, write_csv("orders_2026-12-15.csv", GOOD), warehouse)
    assert result.status == LOADED and result.rows_loaded == 2
    assert result.run_date == date(2026, 12, 15)
    assert warehouse.count("orders") == 2


def test_rerunning_the_same_file_is_skipped(contract, warehouse, write_csv):
    path = write_csv("orders_2026-12-15.csv", GOOD)
    run_load(contract, path, warehouse)
    again = run_load(contract, path, warehouse)
    assert again.status == SKIPPED_DUPLICATE
    assert warehouse.count("orders") == 2
    assert len(warehouse.runs("orders")) == 1


def test_bad_rows_are_quarantined_and_good_rows_load(contract, warehouse, write_csv):
    text = GOOD + "3,C3,2026-12-15,lost,1,\n"
    result = run_load(contract, write_csv("orders_2026-12-15.csv", text), warehouse)
    assert result.status == LOADED_WITH_QUARANTINE
    assert (result.rows_loaded, result.rows_quarantined) == (2, 1)
    stored = warehouse.conn.execute("SELECT raw_json, reasons_json FROM _quarantine").fetchall()
    assert json.loads(stored[0][0])[3] == "lost" and "not one of" in json.loads(stored[0][1])[0]


def test_breaking_change_blocks_everything(contract, warehouse, write_csv):
    text = "order_id,customer_id,order_date,status,note\n1,C1,2026-12-15,placed,\n"
    result = run_load(contract, write_csv("orders_2026-12-15.csv", text), warehouse)
    assert result.status == BLOCKED and result.rows_loaded == 0
    assert warehouse.table_columns("orders") == []
    assert warehouse.runs("orders")[0]["breaking_changes"] == 1


def test_stale_data_blocks(contract, warehouse, write_csv):
    result = run_load(contract, write_csv("orders.csv", GOOD), warehouse, run_date=date(2026, 12, 20))
    assert result.status == BLOCKED
    assert result.freshness_age_days == 5
    assert "5 days old" in result.file_issues[0]


def test_too_many_bad_rows_blocks(base_dict, warehouse, write_csv):
    base_dict["max_quarantine_rate"] = 0.1
    contract = parse_contract(base_dict)
    text = GOOD + "3,C3,2026-12-15,lost,1,\n"
    result = run_load(contract, write_csv("orders_2026-12-15.csv", text), warehouse)
    assert result.status == BLOCKED and result.rows_quarantined == 0
    assert "33% of rows failed" in result.file_issues[0]


def test_empty_file_blocks(contract, warehouse, write_csv):
    result = run_load(contract, write_csv("orders_2026-12-15.csv", ""), warehouse)
    assert result.status == BLOCKED and result.file_issues == ["the file is empty"]


def test_dry_run_writes_nothing(contract, warehouse, write_csv):
    result = run_load(contract, write_csv("orders_2026-12-15.csv", GOOD), warehouse, dry_run=True)
    assert result.status == LOADED and result.dry_run
    assert warehouse.runs("orders") == [] and warehouse.table_columns("orders") == []


def test_a_later_file_corrects_an_earlier_row(contract, warehouse, write_csv):
    run_load(contract, write_csv("orders_2026-12-15.csv", GOOD), warehouse)
    fix = "order_id,customer_id,order_date,status,amount,note\n1,C1,2026-12-16,shipped,9.5,\n"
    run_load(contract, write_csv("orders_2026-12-16.csv", fix), warehouse)
    status = warehouse.conn.execute("SELECT status FROM orders WHERE order_id = 1").fetchone()[0]
    assert status == "shipped" and warehouse.count("orders") == 2


def test_day_over_day_uses_the_last_loaded_file_only(contract, warehouse, write_csv):
    run_load(contract, write_csv("orders_2026-12-15.csv", GOOD), warehouse)
    broken = "order_id,customer_id,order_date,status,note\n5,C5,2026-12-16,placed,\n"
    run_load(contract, write_csv("orders_2026-12-16.csv", broken), warehouse)
    third = GOOD.replace("2026-12-15", "2026-12-17").replace("\n1,", "\n7,").replace("\n2,", "\n8,")
    result = run_load(contract, write_csv("orders_2026-12-17.csv", third), warehouse)
    assert result.status == LOADED
    assert not any(c.kind == "removed" for c in result.previous_changes)


def test_new_contract_version_adds_the_column(base_dict, warehouse, write_csv):
    contract = parse_contract(base_dict)
    run_load(contract, write_csv("orders_2026-12-15.csv", GOOD), warehouse)
    base_dict["version"] = 2
    base_dict["columns"].append({"name": "channel", "type": "string"})
    v2 = parse_contract(base_dict)
    text = "order_id,customer_id,order_date,status,amount,note,channel\n9,C9,2026-12-16,placed,1,,web\n"
    result = run_load(v2, write_csv("orders_2026-12-16.csv", text), warehouse)
    assert result.status == LOADED and result.contract_changes == []
    assert "channel" in warehouse.table_columns("orders")
    assert warehouse.conn.execute("SELECT channel FROM orders WHERE order_id = 9").fetchone()[0] == "web"


def test_run_date_from_name():
    assert run_date_from_name(EXAMPLES / "orders_2026-12-14.csv") == date(2026, 12, 14)
    assert run_date_from_name(EXAMPLES / "orders.csv") is None


def test_example_week_tells_the_whole_story(orders_contract, warehouse):
    statuses = [run_load(orders_contract, p, warehouse).status for p in sorted(EXAMPLES.glob("*.csv"))]
    assert statuses == [LOADED, LOADED_WITH_QUARANTINE, LOADED_WITH_QUARANTINE, BLOCKED, BLOCKED]
    assert warehouse.count("orders") == 25
    assert warehouse.conn.execute("SELECT COUNT(*) FROM _quarantine").fetchone()[0] == 3
