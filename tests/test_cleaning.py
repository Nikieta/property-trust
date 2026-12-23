from collections import Counter

import pytest

from app.cleaning import clean_address, clean_file
from app.csv_reader import CsvError, read_csv
from app.dates import infer_orders, parse_date
from app.rules import RulesError, load_rules

from .conftest import ROOT, TODAY, clean, make_csv


def cell(rules, name, raw, **extra):
    return clean(rules, {name: raw, **extra})[0].cells[name]


@pytest.mark.parametrize("raw, address, unit", [
    ("8302 ASH AVE", "8302 Ash Ave", ""),
    ("1238  ash Drive", "1238 Ash Dr", ""),
    ("12 N. Elm Street, Apt. 4b", "12 N Elm St", "4B"),
    ("12 Elm St #7", "12 Elm St", "7"),
    ("12 North St", "12 North St", ""),       # a street called North
    ("9 McKinney ave", "9 McKinney Ave", ""),
    ("5th Avenue", "", ""),                    # no house number
    ("Elm St", "", ""),
])
def test_address(rules, raw, address, unit):
    assert clean_address(raw, rules) == (address, unit)


@pytest.mark.parametrize("raw, city, suggestion", [
    ("DALLAS ", "Dallas", None), ("Ft Worth", "Fort Worth", None),
    ("Huston", "Huston", "Houston"),            # looks wrong, so ask
    ("austin", "Austin", None),                 # new city, not a misspelling
])
def test_city(rules, raw, city, suggestion):
    row = clean(rules, {"city": raw})[0]
    assert (row.city, row.city_suggestion) == (city, suggestion)


@pytest.mark.parametrize("raw, state, value, problem, hint", [
    ("75236", "TX", "75236", None, None),
    ("75236-9363", "TX", "75236", None, None),
    ("", "TX", None, "missing", None),
    ("7523", "TX", None, "incomplete", None),   # never completed for them
    ("2139", "MA", None, "incomplete", "02139"),
    ("90210", "TX", None, "impossible", None),
    ("752E6", "TX", None, "unreadable", None),
])
def test_zip(rules, raw, state, value, problem, hint):
    result = cell(rules, "zip", raw, state=state)
    assert (result.value, result.problem, result.hint) == (value, problem, hint)


@pytest.mark.parametrize("name, raw, value, problem", [
    ("list_price", "$144,000.0", 144000, None), ("list_price", "$285K", 285000, None),
    ("list_price", "10000", 10000, None), ("list_price", "9999", None, "impossible"),
    ("list_price", "9999999", None, "impossible"), ("list_price", "-200000", None, "impossible"),
    ("list_price", "1,85,000", None, "unreadable"), ("list_price", "call agent", None, "unreadable"),
    ("sqft", "2,630 sqft", 2630, None), ("sqft", "120", None, "impossible"),
    ("beds", "3 br", 3, None), ("beds", "2.5", None, "impossible"), ("beds", "N/A", None, "missing"),
    ("baths", "2.5", 2.5, None), ("beds", "3k", None, "unreadable"),
])
def test_numbers(rules, name, raw, value, problem):
    result = cell(rules, name, raw)
    assert (result.value, result.problem) == (value, problem)


def test_date_order_must_be_proven_by_the_file():
    proof = infer_orders(["17-11-2026", "25-01-2026", "13-02-2026"], 3)
    assert parse_date("02-04-2026", proof) == ("2026-04-02", None)
    mixed = infer_orders(["17-11-2026", "25-01-2026", "13-02-2026", "02-25-2026"], 3)
    assert parse_date("02-04-2026", mixed) == (None, "ambiguous")
    assert parse_date("17-11-2026", mixed) == ("2026-11-17", None)   # only one possible reading
    assert parse_date("31-02-2026", proof) == (None, "unreadable")


def test_future_date_is_not_used(rules):
    assert cell(rules, "listed_date", "2026-12-24").problem == "future"
    assert cell(rules, "listed_date", "2026-12-23").value == "2026-12-23"


@pytest.mark.parametrize("change, words", [
    ({"address": "Elm St"}, "house number"), ({"city": ""}, "city"), ({"state": "ZZ"}, "state"),
    ({"address": "12 Elm St Apt 4", "unit": "5"}, "unit"),
])
def test_unusable_rows_are_rejected_with_a_reason(rules, change, words):
    assert words in clean(rules, change)[0].reject_reason


def test_every_change_has_old_new_rule_and_reason(rules):
    row = clean(rules, {"city": "DALLAS", "sqft": "120", "beds": "3.0"})[0]
    changes = {change["field"]: change for change in row.changes}
    assert changes["city"] == {"field": "city", "old": "DALLAS", "new": "Dallas", "rule": "city.format",
                               "reason": changes["city"]["reason"]}
    assert (changes["sqft"]["old"], changes["sqft"]["new"], changes["sqft"]["rule"]) == ("120", "", "sqft.impossible")
    assert "beds" not in changes          # 3.0 is already 3
    assert all(change["reason"] for change in row.changes)


def test_column_name_variants(rules):
    file = read_csv(b"Street Address,TOWN,st,Zip-Code,Bedrooms,BA,Living Area,Asking Price,Data_Source,Notes\n"
                    b"1 Elm St,Dallas,TX,75236,3,2,1500,200000,county,hi\n", rules)
    assert file.missing == [] and file.ignored == ["Notes"]
    assert file.columns["list_price"] == "Asking Price"
    assert file.rows[0]["values"]["Notes"] == "hi"


def test_missing_columns_are_named(rules):
    assert read_csv(b"address,city\n1 Elm St,Dallas\n", rules).missing == [
        "state", "zip", "beds", "baths", "sqft", "list_price", "source"]


@pytest.mark.parametrize("content, words", [
    (b"", "header row"), (b"address,city\n", "header row"), (b"a\0b", "CSV"),
    (b"price,Price \n1,2\n", "both look like"), (b"city,city\n1,2\n", "twice"),
    (b'address,city\n"1 Elm,Dallas\n', "broken"),
])
def test_unreadable_files_fail_clearly(rules, content, words):
    with pytest.raises(CsvError, match=words):
        read_csv(content, rules)


def test_row_with_wrong_column_count_is_rejected(rules):
    content = make_csv({}) + b"1 Oak St,Dallas\n"
    rows = clean_file(read_csv(content, rules), rules, TODAY)
    assert rows[0].reject_reason is None and "columns" in rows[1].reject_reason


def test_broken_rules_file_is_explained(tmp_path):
    text = (ROOT / "rules.yaml").read_text()
    path = tmp_path / "rules.yaml"
    path.write_text(text.replace("sqft: {min: 300, max: 10000}", "sqft: {min: 300, max: 3}"))
    with pytest.raises(RulesError, match="sqft"):
        load_rules(path)
    path.write_text("limits: [")
    with pytest.raises(RulesError, match="YAML"):
        load_rules(path)


def test_challenge_file_counts(rules, messy_csv):
    """These numbers were counted separately, before this code existed."""
    rows = clean_file(read_csv(messy_csv, rules), rules, TODAY)
    problems = Counter(f"{name}.{c.problem}" for row in rows for name, c in row.cells.items() if c.problem)
    assert len(rows) == 187 and not any(row.reject_reason for row in rows)
    assert problems == {
        "zip.missing": 12, "zip.incomplete": 15, "beds.missing": 20, "baths.missing": 21, "sqft.missing": 6,
        "sqft.impossible": 10, "list_price.impossible": 10, "listed_date.future": 4,
    }
    fixes = Counter(change["rule"] for row in rows for change in row.changes)
    assert (fixes["city.format"], fixes["list_price.format"], fixes["sqft.format"]) == (66, 12, 5)
