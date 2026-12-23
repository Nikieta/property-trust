from collections import Counter

import pytest

from app.cleaning import clean_file
from app.csv_reader import read_csv
from app.merging import build

from .conftest import TODAY, clean


def merged(rules, *rows, decisions=()):
    return build(clean(rules, *rows), list(decisions), rules)


def decide(record, action="set", field=None, value=None, other=None, evidence=(), person="Ana", note=""):
    return {"action": action, "keys": sorted(record.keys), "other_keys": sorted(other.keys) if other else [],
            "field": field, "value": value, "evidence": list(evidence), "person": person, "note": note}


def test_same_address_and_city_merge_even_if_zip_is_missing(rules):
    result = merged(rules, {"address": "12 ELM STREET", "zip": ""}, {"city": "DALLAS", "source": "legacy"})
    assert len(result.records) == 1
    assert result.records[0].fields["zip"].value == "75236"


def test_same_address_and_zip_merge_even_if_city_differs(rules):
    result = merged(rules, {}, {"city": "Dallaz", "source": "legacy"})
    assert len(result.records) == 1
    assert result.records[0].group.city == "Dallas" and result.records[0].status == "ready"


def test_same_address_in_another_city_and_zip_stays_apart(rules):
    result = merged(rules, {}, {"city": "Houston", "zip": "77040"})
    assert len(result.records) == 2 and not result.near_matches


def test_different_units_never_merge_and_are_never_offered(rules):
    result = merged(rules, {"unit": "1"}, {"address": "12 Elm St Apt 2"}, {"address": "12 Elm St #1"})
    assert sorted(len(record.rows) for record in result.records) == [1, 2]
    assert not result.near_matches


def test_a_person_cannot_join_two_units_through_the_plain_address(rules):
    rows = [{}, {"unit": "1"}, {"unit": "2"}]
    plain, one, two = merged(rules, *rows).records
    result = merged(rules, *rows, decisions=[decide(plain, "same", other=one), decide(plain, "same", other=two)])
    assert sorted(len(record.rows) for record in result.records) == [1, 2]


@pytest.mark.parametrize("other, words", [
    ({"address": "12 Elm Ave"}, "street type"), ({"address": "12 N Elm St"}, "direction"),
    ({"unit": "4"}, "unit"), ({"city": "Dalas", "zip": ""}, "city names"),
])
def test_near_matches_are_held_for_review(rules, other, words):
    result = merged(rules, {}, other)
    assert [words in match.reason for match in result.near_matches] == [True]
    assert {record.status for record in result.records} == {"review"}


@pytest.mark.parametrize("a, b", [
    ("12 Hickory Ln", "12 Hickry Ln"), ("12 Magnolia Ct", "12 Magnollia Ct")])
def test_street_typos_are_near_matches(rules, a, b):
    assert len(merged(rules, {"address": a}, {"address": b}).near_matches) == 1


@pytest.mark.parametrize("a, b", [
    ("12 Elm St", "14 Elm St"), ("12 115th St", "12 116th St"), ("12 Oak St", "12 Ash St")])
def test_neighbours_are_not_near_matches(rules, a, b):
    assert not merged(rules, {"address": a}, {"address": b}).near_matches


def test_near_match_decisions(rules):
    rows = [{"address": "12 Hickory Ln"}, {"address": "12 Hickry Ln", "source": "legacy"}]
    a, b = merged(rules, *rows).records
    same = decide(a, "same", other=b)
    assert [len(r.rows) for r in merged(rules, *rows, decisions=[same]).records] == [2]
    apart = merged(rules, *rows, decisions=[decide(a, "different", other=b)])
    assert not apart.near_matches and {r.status for r in apart.records} == {"ready"}
    undone = merged(rules, *rows, decisions=[same, decide(a, "undo")])
    assert len(undone.near_matches) == 1


@pytest.mark.parametrize("name, county, partner, winner", [
    ("beds", "4", "3", 4), ("baths", "1", "2", 1), ("sqft", "1600", "1500", 1600), ("zip", "75201", "75236", "75201"),
    ("beds", "", "3", 3),                  # a blank county value never wins
    ("sqft", "120", "1500", 1500),         # nor does an impossible one
    ("list_price", "206000", "200000", 200000),
])
def test_winner_depends_on_the_field(rules, name, county, partner, winner):
    record, = merged(rules, {name: county, "source": "county_records"}, {name: partner}).records
    assert (record.fields[name].value, record.status) == (winner, "ready")


def test_legacy_is_last_for_facts_and_county_is_last_for_price(rules):
    record, = merged(rules, {"beds": "5", "list_price": "200000", "source": "legacy"},
                     {"beds": "4", "list_price": "205000", "source": "county"}).records
    assert record.fields["beds"].sources == ["County Records"]
    assert record.fields["list_price"].sources == ["Legacy System"]


@pytest.mark.parametrize("other, status", [("210000", "ready"), ("210001", "review")])
def test_price_gap_over_five_percent_goes_to_review(rules, other, status):
    record, = merged(rules, {}, {"list_price": other, "source": "legacy"}).records
    assert record.status == status
    assert record.fields["list_price"].value == (200000 if status == "ready" else None)


def test_partner_and_agent_disagreeing_in_one_import_goes_to_review(rules):
    record, = merged(rules, {}, {"list_price": "201000", "source": "agent"}).records
    assert record.issues[0].suggestion is None and record.status == "review"


def test_newest_import_wins_between_partner_and_agent(rules):
    old = clean(rules, {"source": "agent"})
    new = clean(rules, {"list_price": "204000"}, sequence=2, first_id=9)
    assert build(old + new, [], rules).records[0].fields["list_price"].value == 204000


def test_a_price_update_from_the_same_source_is_not_a_conflict(rules):
    rows = clean(rules, {}) + clean(rules, {"list_price": "260000"}, sequence=2, first_id=9)
    record, = build(rows, [], rules).records
    assert (record.fields["list_price"].value, record.status) == (260000, "ready")


def test_bad_price_is_rejected_only_when_nothing_can_replace_it(rules):
    alone, = merged(rules, {"list_price": "12"}).records
    assert alone.status == "rejected" and "price" in alone.reject_reason
    helped, = merged(rules, {"list_price": "12"}, {"source": "legacy"}).records
    assert (helped.status, helped.fields["list_price"].value) == ("ready", 200000)
    blank, = merged(rules, {"list_price": ""}).records
    assert blank.status == "review"


def test_probable_extra_digit_is_questioned(rules):
    record, = merged(rules, {"list_price": "2000000"}).records
    assert record.issues[0].kind == "suspicious"


def test_human_choice_wins_until_unseen_data_disagrees(rules):
    record, = merged(rules, {"beds": ""}).records
    choice = decide(record, field="beds", value=3)
    fixed, = merged(rules, {"beds": ""}, decisions=[choice]).records
    assert (fixed.status, fixed.fields["beds"].value, fixed.fields["beds"].sources) == ("ready", 3, ["Ana"])

    rows = clean(rules, {"beds": ""}) + clean(rules, {"beds": "4"}, sequence=2, first_id=9)
    reopened, = build(rows, [choice], rules).records
    assert (reopened.fields["beds"].value, reopened.issues[0].kind) == (3, "contradicts")


def test_confirmed_unknown_gives_way_to_real_data(rules):
    record, = merged(rules, {"beds": ""}).records
    unknown = decide(record, field="beds", value=None)
    assert merged(rules, {"beds": ""}, decisions=[unknown]).records[0].status == "ready"
    assert merged(rules, {"beds": "4"}, decisions=[unknown]).records[0].fields["beds"].value == 4


def test_human_can_reject_and_undo(rules):
    record, = merged(rules, {}).records
    no = decide(record, "reject", note="Demolished")
    assert "Demolished" in merged(rules, {}, decisions=[no]).records[0].reject_reason
    assert merged(rules, {}, decisions=[no, decide(record, "undo")]).records[0].status == "ready"


def test_correcting_a_city_can_complete_a_merge(rules):
    rows = [{}, {"city": "Dalas", "zip": "", "source": "legacy"}]
    result = merged(rules, *rows)
    typo = next(r for r in result.records if r.group.city == "Dalas")
    fixed = merged(rules, *rows, decisions=[decide(typo, field="city", value="Dallas")])
    assert [(len(r.rows), r.status) for r in fixed.records] == [(2, "ready")]


def test_challenge_file(rules, messy_csv):
    rows = clean_file(read_csv(messy_csv, rules), rules, TODAY)
    for i, row in enumerate(rows, start=1):
        row.id = i
    result = build(rows, [], rules)
    assert len(result.records) == 120 and not result.near_matches and len(result.lookalikes) == 29
    assert Counter(r.status for r in result.records) == {"ready": 69, "review": 46, "rejected": 5}
    by_address = {r.group.address: r for r in result.records}
    assert by_address["7562 Magnolia Blvd"].fields["list_price"].value == 106000    # 2.9% gap, county loses
    assert by_address["5244 Sycamore St"].issues[0].suggestion == 218000            # 5.8% gap
    assert by_address["4347 Ash Ave"].issues[0].kind == "conflict"                  # 5.9% gap
    # Only the row with the $12 price knew the bath count.
    rescued = by_address["2952 Hickory Ct"]
    assert (rescued.fields["baths"].value, rescued.fields["list_price"].value, rescued.status) == (2, 176000, "ready")


def test_clean_reference_file_needs_nothing(rules):
    from .conftest import ROOT
    rows = clean_file(read_csv((ROOT / "data/properties.csv").read_bytes(), rules), rules, TODAY)
    for i, row in enumerate(rows, start=1):
        row.id = i
    assert Counter(r.status for r in build(rows, [], rules).records) == {"ready": 30}
