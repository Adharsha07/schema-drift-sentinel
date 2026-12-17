from datetime import date, datetime

from drift_sentinel.contract import ColumnSpec
from drift_sentinel.validate import check_value, freshness_age_days, validate_rows

HEADER = ["order_id", "customer_id", "order_date", "status", "amount", "note"]
POSITIONS = {name: i for i, name in enumerate(HEADER)}


def rules(result):
    return [sorted(v.rule for v in q.violations) for q in result.quarantined]


def test_good_rows_are_typed(contract):
    result = validate_rows(HEADER, [["1", "C1", "2026-12-15", "placed", "9.5", ""]], contract, POSITIONS)
    (row,) = result.good
    assert row == {"order_id": 1, "customer_id": "C1", "order_date": date(2026, 12, 15),
                   "status": "placed", "amount": 9.5, "note": None}


def test_each_rule_is_caught(contract):
    rows = [
        ["", "C1", "2026-12-15", "placed", "1", ""],          # required
        ["2", "C2", "2026-12-15", "lost", "1", ""],           # allowed
        ["3", "C3", "2026-12-15", "placed", "-1", ""],        # range
        ["4", "C4", "15/12/2026", "placed", "1", ""],         # type
        ["5", "C5", "2026-12-15", "placed"],                  # wrong width
    ]
    result = validate_rows(HEADER, rows, contract, POSITIONS)
    assert rules(result) == [["required"], ["allowed"], ["range"], ["type"], ["wrong_width"]]
    assert result.good == []
    assert result.rule_counts["allowed"] == 1


def test_duplicate_primary_key_keeps_the_first(contract):
    rows = [["1", "C1", "2026-12-15", "placed", "1", ""], ["1", "C9", "2026-12-15", "placed", "2", ""]]
    result = validate_rows(HEADER, rows, contract, POSITIONS)
    assert len(result.good) == 1 and result.good[0]["customer_id"] == "C1"
    assert "first seen on row 1" in result.quarantined[0].reasons[0]


def test_missing_optional_column_loads_as_none(contract):
    positions = dict(POSITIONS, note=None)
    result = validate_rows(HEADER[:-1], [["1", "C1", "2026-12-15", "placed", "1"]], contract, positions)
    assert result.good[0]["note"] is None


def test_pattern_and_max_length():
    spec = ColumnSpec("code", "string", pattern=r"C\d{3}", max_length=4)
    assert check_value(spec, "C123")[1] == []
    assert [v.rule for v in check_value(spec, "X12345")[1]] == ["max_length", "pattern"]


def test_freshness_age():
    rows = [{"d": date(2026, 12, 10)}, {"d": datetime(2026, 12, 14, 9, 0)}, {"d": None}]
    assert freshness_age_days(rows, "d", date(2026, 12, 16)) == 2
    assert freshness_age_days([], "d", date(2026, 12, 16)) is None
