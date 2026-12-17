import copy
from pathlib import Path

import pytest

from drift_sentinel.contract import load_contract, parse_contract
from drift_sentinel.warehouse import Warehouse

ROOT = Path(__file__).resolve().parent.parent
CONTRACT_PATH = ROOT / "contracts" / "orders.contract.json"
EXAMPLES = ROOT / "examples" / "orders"

BASE = {
    "table": "orders",
    "version": 1,
    "primary_key": ["order_id"],
    "freshness": {"column": "order_date", "max_age_days": 2},
    "max_quarantine_rate": 0.5,
    "columns": [
        {"name": "order_id", "type": "integer", "nullable": False},
        {"name": "customer_id", "type": "string", "nullable": False, "aliases": ["customer_ref"]},
        {"name": "order_date", "type": "date", "nullable": False},
        {"name": "status", "type": "string", "nullable": False, "allowed": ["placed", "shipped"], "max_length": 8},
        {"name": "amount", "type": "number", "nullable": False, "minimum": 0},
        {"name": "note", "type": "string", "nullable": True},
    ],
}


@pytest.fixture
def base_dict():
    return copy.deepcopy(BASE)


@pytest.fixture
def contract(base_dict):
    return parse_contract(base_dict)


@pytest.fixture
def orders_contract():
    return load_contract(CONTRACT_PATH)


@pytest.fixture
def warehouse():
    wh = Warehouse(":memory:")
    yield wh
    wh.close()


@pytest.fixture
def write_csv(tmp_path):
    def _write(name: str, text: str) -> Path:
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        return path
    return _write
