import json

from drift_sentinel.cli import main
from drift_sentinel.pipeline import run_load
from drift_sentinel.report import to_markdown, write_reports
from drift_sentinel.snowflake_sql import (create_table_sql, quote_ident, snowflake_type, suggest_varchar_length)
from tests.conftest import CONTRACT_PATH, EXAMPLES


def test_identifiers_and_types():
    assert quote_ident("amount") == "AMOUNT"
    assert quote_ident("order date") == '"order date"'
    assert snowflake_type("integer") == "NUMBER(38,0)"
    assert snowflake_type("string", 20) == "VARCHAR(20)"
    assert snowflake_type("unknown") == "VARCHAR"
    assert [suggest_varchar_length(n) for n in (1, 16, 17, 40)] == [16, 16, 32, 64]


def test_create_table_sql(orders_contract):
    ddl = create_table_sql(orders_contract)
    assert ddl.startswith("CREATE TABLE IF NOT EXISTS ORDERS (")
    assert "ORDER_ID NUMBER(38,0) NOT NULL" in ddl
    assert "COUPON_CODE VARCHAR(12)," in ddl
    assert ddl.rstrip().endswith("PRIMARY KEY (ORDER_ID)\n);")


def test_reports_are_written(orders_contract, warehouse, tmp_path):
    for path in sorted(EXAMPLES.glob("*.csv"))[:3]:
        result = run_load(orders_contract, path, warehouse)
    json_path, md_path = write_reports(result, tmp_path)
    data = json.loads(json_path.read_text())
    assert data["status"] == "LOADED_WITH_QUARANTINE"
    assert data["violations_by_rule"] == {"max_length": 1}
    assert "ALTER TABLE ORDERS ALTER COLUMN COUPON_CODE SET DATA TYPE VARCHAR(32);" in data["suggested_snowflake_sql"]
    assert "## Changes since the last load" in md_path.read_text()


def test_markdown_escapes_pipes(contract, warehouse, write_csv):
    text = "order_id,customer_id,order_date,status,amount,note\n1,C1,2026-12-15,a|b,1,\n2,C2,2026-12-15,placed,1,\n"
    result = run_load(contract, write_csv("orders_2026-12-15.csv", text), warehouse)
    assert "'a\\|b'" in to_markdown(result)


def test_cli_run_and_exit_codes(tmp_path, capsys):
    db = str(tmp_path / "wh.db")
    ok = main(["run", "--contract", str(CONTRACT_PATH), "--file", str(EXAMPLES / "orders_2026-12-14.csv"),
               "--db", db, "--reports", str(tmp_path / "reports")])
    blocked = main(["run", "--contract", str(CONTRACT_PATH), "--file", str(EXAMPLES / "orders_2026-12-18.csv"),
                    "--db", db])
    assert (ok, blocked) == (0, 2)
    assert (tmp_path / "reports" / "orders_2026-12-14.md").exists()
    main(["history", "--db", db, "--table", "orders"])
    out = capsys.readouterr().out
    assert "BLOCKED" in out and "2026-12-18" in out


def test_cli_check_is_a_dry_run(tmp_path, capsys):
    db = str(tmp_path / "wh.db")
    code = main(["check", "--contract", str(CONTRACT_PATH), "--file", str(EXAMPLES / "orders_2026-12-14.csv"),
                 "--db", db])
    assert code == 0 and "LOADED" in capsys.readouterr().out
    main(["history", "--db", db, "--table", "orders"])
    assert capsys.readouterr().out == ""


def test_cli_bad_contract(tmp_path, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text('{"table": "x", "columns": []}')
    assert main(["ddl", "--contract", str(bad)]) == 3
    assert "contract error" in capsys.readouterr().err


def test_cli_demo_and_ddl(capsys):
    assert main(["demo"]) == 0
    assert main(["ddl", "--contract", str(CONTRACT_PATH)]) == 0
    out = capsys.readouterr().out
    assert "rows in orders: 25" in out and "CREATE TABLE" in out
