import copy
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest

from app import store
from app.db import APPEND_ONLY, connect, transaction
from app.merging import usable_values

from .conftest import TODAY, make_csv


@pytest.fixture
def db(database):
    conn = connect(database)
    conn.create_tables()
    yield conn
    conn.close()


def upload(db, rules, *rows, content=None, publish=True):
    batch_id = store.stage(db, "test.csv", content or make_csv(*rows), "Ana", rules, TODAY)
    if publish:
        store.publish(db, batch_id, "Ana", rules)
    return batch_id


def records(db, rules):
    return store.current_result(db, rules).records


def set_value(db, rules, record, field, value):
    with transaction(db):
        store.save_decision(db, rules, "Ben", "set", record.keys, field=field, value=value,
                            evidence=usable_values(field, record.rows))


def dump(db, *tables):
    return {t: sorted(tuple(dict(row).values()) for row in db.execute(f"SELECT * FROM {t}")) for t in tables}


def test_staging_does_not_touch_published_records(db, rules):
    upload(db, rules, {})
    before = dump(db, "snapshots", "home_ids")
    batch_id = upload(db, rules, {"list_price": "150000"}, {"address": "9 Oak St"}, publish=False)
    summary, _ = store.batch_preview(db, batch_id, rules)
    assert (summary["records"], summary["matched_existing"]) == (2, 1)
    assert dump(db, "snapshots", "home_ids") == before
    assert records(db, rules)[0].fields["list_price"].value == 200000


def test_missing_columns_hold_the_batch_for_good(db, rules):
    batch_id = store.stage(db, "x.csv", b"address,city\n1 Elm St,Dallas\n", "Ana", rules, TODAY)
    batch = store.get_batch(db, batch_id)
    assert batch["status"] == "held" and "list_price" in batch["hold_reason"]
    with pytest.raises(store.StoreError, match="missing required columns"):
        store.publish(db, batch_id, "Ana", rules, note="please")


@pytest.mark.parametrize("bad, status", [(1, "staged"), (2, "held")])
def test_more_than_a_quarter_rejected_holds_the_batch(db, rules, bad, status):
    """1 of 4 is exactly 25%, which is allowed. 2 of 5 is not."""
    rows = [{"address": f"{i} Oak St"} for i in range(1, 4)] + [{"address": "no number"}, {"list_price": "12"}][:bad]
    batch_id = upload(db, rules, *rows, publish=False)
    assert store.get_batch(db, batch_id)["status"] == status


def test_held_batch_needs_a_reason_to_publish(db, rules):
    batch_id = upload(db, rules, {}, {"address": "none"}, publish=False)
    with pytest.raises(store.StoreError, match="say why"):
        store.publish(db, batch_id, "Ana", rules)
    assert not records(db, rules)
    store.publish(db, batch_id, "Ana", rules, note="Known bad rows")
    assert store.get_batch(db, batch_id)["events"][-1]["note"] == "Known bad rows"


def test_same_file_twice_is_refused(db, rules):
    content = make_csv({}, {"address": "9 Oak St"})
    first = upload(db, rules, content=content)
    before = dump(db, "raw_rows", "changes", "batches")
    for copy in (content, content.replace(b"\r\n", b"\n"), b"\xef\xbb\xbf" + content):
        with pytest.raises(store.DuplicateFile) as error:
            store.stage(db, "renamed.csv", copy, "Ana", rules, TODAY)
        assert error.value.batch_id == first
    assert dump(db, "raw_rows", "changes", "batches") == before


def test_same_rows_in_a_different_file_do_not_create_duplicates(db, rules):
    upload(db, rules, {}, {"address": "9 Oak St"})
    upload(db, rules, {"address": "9 Oak St"}, {})
    assert len(records(db, rules)) == 2
    assert {r.status for r in records(db, rules)} == {"ready"}


def test_rollback_restores_the_previous_state(db, rules):
    upload(db, rules, {})
    before = dump(db, "snapshots")
    second = upload(db, rules, {"list_price": "150000"}, {"address": "9 Oak St"})
    assert records(db, rules)[0].fields["list_price"].value == 150000
    store.roll_back(db, second, "Ana", rules)
    assert dump(db, "snapshots") == before
    assert db.execute("SELECT COUNT(*) AS n FROM raw_rows").fetchone()["n"] == 3   # raw rows are kept
    with pytest.raises(store.StoreError, match="rolled back"):
        store.roll_back(db, second, "Ana", rules)


def test_an_older_import_can_be_rolled_back(db, rules):
    first = upload(db, rules, {})
    upload(db, rules, {"address": "9 Oak St"})
    store.roll_back(db, first, "Ana", rules)
    assert [r.group.address for r in records(db, rules)] == ["9 Oak St"]


def test_decisions_and_record_numbers_survive_rollback_and_reimport(db, rules):
    content = make_csv({"beds": ""})
    first = upload(db, rules, content=content)
    record, = records(db, rules)
    number = store.record_ids(db, store.current_result(db, rules)).values()
    set_value(db, rules, record, "beds", 4)
    store.roll_back(db, first, "Ana", rules)
    assert not records(db, rules)
    upload(db, rules, content=content)       # allowed again after a rollback
    record, = records(db, rules)
    assert (record.fields["beds"].value, record.status) == (4, "ready")
    assert list(store.record_ids(db, store.current_result(db, rules)).values()) == list(number)


def test_decision_applies_when_the_next_file_writes_the_home_differently(db, rules):
    upload(db, rules, {"beds": ""})
    set_value(db, rules, records(db, rules)[0], "beds", 4)
    upload(db, rules, {"beds": "", "address": "12 ELM STREET", "city": "DALLAS "})
    record, = records(db, rules)
    assert (record.fields["beds"].value, record.status) == (4, "ready")


def test_corrected_city_keeps_later_decisions(db, rules):
    upload(db, rules, {"city": "Dalas", "zip": "", "beds": ""})
    set_value(db, rules, records(db, rules)[0], "city", "Dallas")
    set_value(db, rules, records(db, rules)[0], "beds", 4)
    set_value(db, rules, records(db, rules)[0], "zip", "75236")
    record, = records(db, rules)
    assert (record.group.city, record.fields["beds"].value, record.status) == ("Dallas", 4, "ready")
    assert len(set(store.record_ids(db, store.current_result(db, rules)).values())) == 1
    assert db.execute("SELECT COUNT(*) AS n FROM snapshots").fetchone()["n"] == 1


def test_history_is_complete_and_cannot_be_edited(db, rules):
    upload(db, rules, {"beds": "", "city": "DALLAS"}, {"source": "legacy"})
    record, = records(db, rules)
    number, = store.record_ids(db, store.current_result(db, rules)).values()
    set_value(db, rules, record, "beds", 5)
    log = {(c["field"], c["old_value"], c["new_value"], c["rule"], c["person"]) for c in store.history(db, record, number)}
    assert ("city", "DALLAS", "Dallas", "city.format", "Automatic rule") in log
    assert ("beds", "", "3", "merge.fill", "Automatic rule") in log
    assert ("beds", "3", "5", "human", "Ben") in log
    assert all(c["at"] and c["reason"] for c in store.history(db, record, number))
    for table in APPEND_ONLY:
        with pytest.raises((sqlite3.IntegrityError, psycopg.errors.RaiseException)):
            db.execute(f"DELETE FROM {table}")
        with pytest.raises((sqlite3.IntegrityError, psycopg.errors.RaiseException)):
            column = "line" if table == "raw_rows" else "at"
            db.execute(f"UPDATE {table} SET {column} = {column}")


def test_a_failed_publish_changes_nothing(db, rules, monkeypatch):
    batch_id = upload(db, rules, {}, publish=False)
    before = dump(db, "batches", "changes", "home_ids", "snapshots")
    monkeypatch.setattr(store, "_why", lambda record: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        store.publish(db, batch_id, "Ana", rules)
    assert dump(db, "batches", "changes", "home_ids", "snapshots") == before


def test_quality_score_and_comparison(db, rules):
    first = upload(db, rules, {"beds": ""}, {"address": "9 Oak St"}, {"source": "legacy", "address": "7 Oak St"})
    summary = store.get_batch(db, first)["summary"]
    assert (summary["quality"]["usable"], summary["quality"]["score"]) == (2, 67)
    assert summary["sources"]["Partner Feed"]["score"] == 50
    assert summary["sources"]["Partner Feed"]["complete"]["beds"] == 50
    # Human work must not improve the feed's score.
    record = next(r for r in records(db, rules) if r.status == "review")
    set_value(db, rules, record, "beds", 3)
    second = upload(db, rules, {"beds": "", "status": "Pending"})
    assert store.get_batch(db, second)["summary"]["quality"]["score"] == 0
    assert store.get_batch(db, second)["summary"]["status"]["ready"] == 1
    previous = store.previous_quality(db, store.get_batch(db, second))
    assert previous["Partner Feed"]["score"] == 50
    assert store.previous_quality(db, store.get_batch(db, first)) == {}


def test_challenge_file_summary(db, rules, messy_csv):
    batch_id = upload(db, rules, content=messy_csv)
    summary = store.get_batch(db, batch_id)["summary"]
    assert summary["status"] == {"ready": 69, "review": 46, "rejected": 5}
    assert (summary["rows"], summary["records"], summary["repeats"]) == (187, 120, 67)
    assert summary["fixed"]["Gaps filled from matching rows"] == 7 + 8 + 9 + 9 + 5  # ZIP, beds, baths, sqft, price
    problems = {p["name"]: (p["before"], p["after"]) for p in summary["problems"]}
    assert problems["ZIP missing or unusable"] == (27, 20)
    assert problems["Beds missing or unusable"] == (20, 11)
    price = next(p for p in summary["problems"] if p["name"].startswith("List price"))
    assert (price["before"], price["after"], price["rejected"]) == (10, 0, 5)


def test_changed_source_order_applies_on_restart_and_is_logged(db, rules):
    upload(db, rules, {"beds": "3"}, {"beds": "4", "source": "county"})
    assert records(db, rules)[0].fields["beds"].value == 4
    edited = copy.deepcopy(rules)
    edited["source_priority"]["house_facts"]["order"].reverse()
    store.refresh_after_rule_change(db, edited)
    last = db.execute("SELECT * FROM changes ORDER BY id DESC LIMIT 1").fetchone()
    assert (last["old_value"], last["new_value"]) == ("4", "3") and "rules.yaml" in last["reason"]


def test_simultaneous_uploads_of_one_file_store_it_once(db, database, rules):
    def attempt(_):
        conn = connect(database)
        try:
            conn.create_tables()
            return store.stage(conn, "x.csv", make_csv({}), "Ana", rules, TODAY)
        except store.DuplicateFile:
            return None
        finally:
            conn.close()

    with ThreadPoolExecutor(6) as pool:
        stored = [batch for batch in pool.map(attempt, range(6)) if batch]
    assert len(stored) == 1
    assert db.execute("SELECT COUNT(*) AS n FROM raw_rows").fetchone()["n"] == 1
