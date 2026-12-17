from drift_sentinel.drift import (BREAKING, INFO, SAFE, compare_to_contract, compare_to_previous, fits,
                                  name_similarity, value_overlap)
from drift_sentinel.infer import profile

HEADER = ["order_id", "customer_id", "order_date", "status", "amount", "note"]
ROW = ["1", "C1", "2026-12-15", "placed", "9.50", ""]


def kinds(diff, severity=None):
    return {(c.kind, c.column) for c in diff.changes if severity is None or c.severity == severity}


def test_matching_file_has_no_changes(contract):
    diff = compare_to_contract(profile(HEADER, [ROW]), contract)
    assert diff.changes == []
    assert diff.positions["amount"] == 4


def test_new_column_is_safe_with_alter_sql(contract):
    diff = compare_to_contract(profile(HEADER + ["channel"], [ROW + ["web"]]), contract)
    (change,) = diff.changes
    assert (change.kind, change.severity) == ("added", SAFE)
    assert change.sql == ("ALTER TABLE ORDERS ADD COLUMN CHANNEL VARCHAR(16);",)


def test_missing_required_column_is_breaking(contract):
    header = [h for h in HEADER if h != "amount"]
    row = [v for h, v in zip(HEADER, ROW) if h != "amount"]
    diff = compare_to_contract(profile(header, [row]), contract)
    assert ("removed", "amount") in kinds(diff, BREAKING)
    assert diff.positions["amount"] is None


def test_missing_optional_column_is_safe(contract):
    diff = compare_to_contract(profile(HEADER[:-1], [ROW[:-1]]), contract)
    assert kinds(diff) == {("removed", "note")}
    assert diff.breaking == []


def test_declared_alias_is_a_safe_rename(contract):
    header = ["order_id", "customer_ref", "order_date", "status", "amount", "note"]
    diff = compare_to_contract(profile(header, [ROW]), contract)
    assert kinds(diff) == {("renamed", "customer_id")}
    assert diff.safe and diff.positions["customer_id"] == 1


def test_undeclared_rename_is_breaking_and_suggests_alias(contract):
    header = ["orderid"] + HEADER[1:]
    diff = compare_to_contract(profile(header, [ROW]), contract)
    (change,) = diff.breaking
    assert change.kind == "renamed" and '"aliases": ["orderid"]' in change.detail
    assert not any(c.kind == "added" for c in diff.changes)


def test_rename_found_by_values_when_names_differ(contract):
    previous = profile(HEADER, [["1", "C1", "2026-12-14", "placed", "9.5", "a"],
                                ["2", "C2", "2026-12-14", "placed", "1.0", "b"]])
    header = ["order_id", "client", "order_date", "status", "amount", "note"]
    current = profile(header, [["3", "C1", "2026-12-15", "placed", "2", ""], ["4", "C2", "2026-12-15", "placed", "3", ""]])
    diff = compare_to_contract(current, contract, previous)
    assert ("renamed", "customer_id") in kinds(diff, BREAKING)


def test_incompatible_type_is_breaking(contract):
    rows = [["1", "C1", "2026-12-15", "placed", "12.50 USD", ""], ["2", "C2", "2026-12-15", "placed", "3 USD", ""]]
    diff = compare_to_contract(profile(HEADER, rows), contract)
    assert ("retyped", "amount") in kinds(diff, BREAKING)


def test_integer_values_fit_a_number_column(contract):
    rows = [["1", "C1", "2026-12-15", "placed", "12", ""]]
    assert compare_to_contract(profile(HEADER, rows), contract).changes == []


def test_longer_strings_are_a_safe_widening(contract):
    rows = [["1", "C1", "2026-12-15", "delivered_late", "1", ""]]
    diff = compare_to_contract(profile(HEADER, rows), contract)
    (change,) = [c for c in diff.changes if c.kind == "widened"]
    assert change.severity == SAFE
    assert change.sql == ("ALTER TABLE ORDERS ALTER COLUMN STATUS SET DATA TYPE VARCHAR(16);",)


def test_reordered_columns_are_safe(contract):
    header = ["customer_id", "order_id"] + HEADER[2:]
    row = ["C1", "1"] + ROW[2:]
    diff = compare_to_contract(profile(header, [row]), contract)
    assert kinds(diff) == {("reordered", "*")}
    assert diff.positions["order_id"] == 1


def test_duplicate_header_is_breaking(contract):
    diff = compare_to_contract(profile(HEADER + ["note"], [ROW + [""]]), contract)
    assert ("duplicate", "note") in kinds(diff, BREAKING)


def test_fits_rules():
    assert fits("integer", "number") and fits("date", "timestamp") and fits("unknown", "integer")
    assert not fits("number", "integer") and not fits("string", "date")


def test_similarity_helpers():
    assert name_similarity("order_id", "orderid") > 0.9
    assert value_overlap(["a", "b"], ["b", "c"]) == 1 / 3
    assert value_overlap([], ["a"]) == 0.0


def test_day_over_day_changes_are_info_only():
    prev = profile(["id", "cust", "qty", "flag"], [["1", "A", "2", "x"], ["2", "B", "3", "y"]])
    cur = profile(["id", "customer", "qty", "new_col"],
                  [["3", "A", "2.5", "z"], ["4", "B", "", "w"]])
    changes = compare_to_previous(prev, cur)
    found = {(c.kind, c.column) for c in changes}
    assert ("renamed", "cust") in found
    assert ("removed", "flag") in found and ("added", "new_col") in found
    assert all(c.severity == INFO for c in changes)


def test_day_over_day_null_spike_and_retype():
    prev = profile(["id", "qty"], [["1", "2"], ["2", "3"], ["3", "4"]])
    cur = profile(["id", "qty"], [["4", "2.5"], ["5", ""], ["6", ""]])
    found = {(c.kind, c.column) for c in compare_to_previous(prev, cur)}
    assert ("retyped", "qty") in found and ("null_spike", "qty") in found
