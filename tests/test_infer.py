from datetime import date, datetime

import pytest

from drift_sentinel.infer import ObservedSchema, infer_type, is_null, parse_value, profile


@pytest.mark.parametrize("raw, type_, expected", [
    ("42", "integer", 42),
    (" -7 ", "integer", -7),
    ("3.5", "number", 3.5),
    ("10", "number", 10.0),
    ("TRUE", "boolean", True),
    ("no", "boolean", False),
    ("2026-12-15", "date", date(2026, 12, 15)),
    ("2026-12-15T08:30:00Z", "timestamp", datetime.fromisoformat("2026-12-15T08:30:00+00:00")),
    ("hello", "string", "hello"),
])
def test_parse_value(raw, type_, expected):
    assert parse_value(raw, type_) == expected


@pytest.mark.parametrize("raw, type_", [
    ("4.2", "integer"), ("abc", "number"), ("nan", "number"), ("maybe", "boolean"),
    ("2026-02-30", "date"), ("15/12/2026", "date"), ("2026-12-15", "timestamp"),
])
def test_parse_value_rejects(raw, type_):
    with pytest.raises(ValueError):
        parse_value(raw, type_)


def test_null_tokens():
    assert is_null("") and is_null("  ") and is_null("NULL") and is_null(None)
    assert not is_null("0")


@pytest.mark.parametrize("values, expected", [
    (["1", "2", "3"], "integer"),
    (["1", "2.5"], "number"),
    (["true", "false", ""], "boolean"),
    (["2026-12-01", "2026-12-02"], "date"),
    (["2026-12-01 10:00", "2026-12-02T11:00:00"], "timestamp"),
    (["12.50 USD", "3.00 USD"], "string"),
    (["", "null"], "unknown"),
])
def test_infer_type(values, expected):
    assert infer_type(values) == expected


def test_one_bad_cell_does_not_change_the_type():
    values = [str(i) for i in range(1, 20)] + ["oops"]
    assert infer_type(values) == "integer"
    assert infer_type(values, tolerance=1.0) == "string"


def test_profile_and_round_trip():
    schema = profile(["id", "name"], [["1", "Ann"], ["2", ""], ["3", "Bartholomew"]])
    name = schema.column("name")
    assert name.null_count == 1 and name.max_length == 11
    assert name.null_rate == pytest.approx(1 / 3)
    assert ObservedSchema.from_dict(schema.to_dict()).to_dict() == schema.to_dict()
    assert schema.column("missing") is None
