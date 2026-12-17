import json

import pytest

from drift_sentinel.contract import ContractError, load_contract, parse_contract


def test_example_contract_loads(orders_contract):
    assert orders_contract.table == "orders"
    assert orders_contract.primary_key == ("order_id",)
    assert orders_contract.freshness.max_age_days == 2
    assert orders_contract.alias_map == {"customer_ref": "customer_id"}


def test_column_lookup(contract):
    assert contract.column("amount").type == "number"
    assert contract.has_column("note")
    assert not contract.has_column("missing")
    assert contract.names[0] == "order_id"


@pytest.mark.parametrize("mutate, message", [
    (lambda d: d["columns"][0].update(type="money"), "type must be one of"),
    (lambda d: d["columns"].append({"name": "order_id", "type": "integer"}), "duplicate column"),
    (lambda d: d.update(primary_key=["nope"]), "primary key column nope"),
    (lambda d: d["columns"][0].update(nullable=True), "must have nullable: false"),
    (lambda d: d["columns"][0].update(max_length=5), "max_length only applies to strings"),
    (lambda d: d["columns"][4].update(minimum=10, maximum=1), "minimum is larger"),
    (lambda d: d["columns"][1].update(pattern="("), "bad pattern"),
    (lambda d: d["columns"][5].update(aliases=["order_id"]), "already a column name"),
    (lambda d: d.update(freshness={"column": "amount", "max_age_days": 1}), "date or timestamp"),
    (lambda d: d.update(max_quarantine_rate=1.5), "between 0 and 1"),
    (lambda d: d.update(table="orders; drop"), "plain identifier"),
    (lambda d: d["columns"][3].update(allowed=[]), "non-empty list"),
])
def test_bad_contracts_are_rejected(base_dict, mutate, message):
    mutate(base_dict)
    with pytest.raises(ContractError, match=message):
        parse_contract(base_dict)


def test_alias_used_twice_is_rejected(base_dict):
    base_dict["columns"][5]["aliases"] = ["customer_ref"]
    with pytest.raises(ContractError, match="used twice"):
        parse_contract(base_dict)


def test_load_contract_reports_bad_json(tmp_path):
    path = tmp_path / "c.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ContractError, match="not valid JSON"):
        load_contract(path)


def test_load_contract_from_file(tmp_path, base_dict):
    path = tmp_path / "c.json"
    path.write_text(json.dumps(base_dict), encoding="utf-8")
    assert load_contract(path).version == 1
