"""The whole flow through the real pages."""

import csv
import io
import re

import pytest
from fastapi.testclient import TestClient

from app.main import create_app

from .conftest import ROOT, make_csv


@pytest.fixture
def path(database):
    return database


def open_app(path, person="Ana"):
    client = TestClient(create_app(path, ROOT / "rules.yaml"))
    if person:
        client.post("/person", data={"person": person})
    return client


@pytest.fixture
def web(path):
    return open_app(path)


def upload(web, content, publish=True, **data):
    page = web.post("/imports", files={"file": ("test.csv", content, "text/csv")})
    assert page.status_code == 200, page.text
    if publish:
        done = web.post(f"{page.url.path}/publish", data=data)
        assert done.status_code == 200, done.text
    return page


def exported(web):
    return list(csv.DictReader(io.StringIO(web.get("/export.csv").text)))


def seen(web, number):
    return re.search(r'name="seen" value="(\w+)"', web.get(f"/records/{number}").text)[1]


def decide(web, number, action, **data):
    return web.post(f"/records/{number}/decide", data={"action": action, "seen": seen(web, number), **data})


def test_every_action_needs_a_name(path):
    web = open_app(path, person=None)
    reply = web.post("/imports", files={"file": ("x.csv", make_csv({}), "text/csv")})
    assert reply.status_code == 409 and "Enter your name" in reply.text


@pytest.mark.parametrize("referer, back", [
    ("https://testserver/review?kind=gaps", "/review?kind=gaps"),   # https outside, http inside
    ("https://evil.example/review", "/"), ("https://testserver//evil.example", "/"), ("", "/"),
])
def test_saving_a_name_returns_to_our_own_page_only(web, referer, back):
    reply = web.post("/person", data={"person": "Ana"}, headers={"referer": referer}, follow_redirects=False)
    assert reply.headers["location"] == back


def test_health(web):
    assert web.get("/health").json() == {"status": "ok"}


def test_missing_database_is_explained():
    reply = open_app(None).get("/")
    assert reply.status_code == 409 and "No database is connected" in reply.text


def test_preview_then_publish_then_export(web):
    page = upload(web, make_csv({}), publish=False)
    assert "This is a preview" in page.text and exported(web) == []
    web.post(f"{page.url.path}/publish")
    assert [row["address"] for row in exported(web)] == ["12 Elm St"]
    web.post(f"{page.url.path}/rollback")
    assert exported(web) == []


def test_bad_uploads_are_explained(web):
    assert "Missing required columns" in upload(web, b"address,city\n1 Elm St,Dallas\n", publish=False).text
    upload(web, make_csv({}))
    again = web.post("/imports", files={"file": ("x.csv", make_csv({}), "text/csv")})
    assert again.status_code == 409 and "already uploaded" in again.text
    broken = web.post("/imports", files={"file": ("x.csv", b"", "text/csv")})
    assert broken.status_code == 400 and "Nothing was imported" in broken.text


def test_edit_persists_across_restart_and_shows_who(web, path):
    upload(web, make_csv({"beds": ""}))
    assert exported(web) == []
    assert decide(web, 1, "edit", field="beds", value="4").status_code == 200
    restarted = open_app(path, "Someone else")
    assert exported(restarted)[0]["beds"] == "4"
    page = restarted.get("/records/1").text
    assert "Set by Ana." in page and "<code>human</code>" in page


def test_approve_reject_unknown_and_undo(web):
    upload(web, make_csv({}, {"source": "legacy", "list_price": "300000"}, {"address": "9 Oak St", "baths": ""}))
    decide(web, 1, "approve", field="list_price")
    decide(web, 2, "unknown", field="baths")
    rows = exported(web)
    assert (rows[0]["list_price"], rows[1]["baths"], rows[1]["confirmed_unknown"]) == ("200000", "", "baths")
    assert decide(web, 2, "reject").status_code == 409            # needs a reason
    decide(web, 2, "reject", note="Sold")
    assert len(exported(web)) == 1
    decide(web, 2, "undo")
    assert "Baths is missing" in web.get("/review").text


def test_typed_values_are_checked_like_imported_ones(web):
    upload(web, make_csv({"sqft": ""}))
    reply = decide(web, 1, "edit", field="sqft", value="45000")
    assert reply.status_code == 409 and "between 300 and 10,000" in reply.text
    assert decide(web, 1, "unknown", field="list_price").status_code == 409


def test_stale_page_cannot_overwrite_a_newer_decision(web):
    upload(web, make_csv({"beds": ""}))
    old = seen(web, 1)
    decide(web, 1, "edit", field="beds", value="4")
    reply = web.post("/records/1/decide", data={"action": "edit", "field": "beds", "value": "2", "seen": old})
    assert reply.status_code == 409 and exported(web)[0]["beds"] == "4"


@pytest.mark.parametrize("action, count", [("same", 1), ("different", 2)])
def test_pair_decisions(web, action, count):
    upload(web, make_csv({"address": "12 Hickory Ln"}, {"address": "12 Hickry Ln"}))
    page = web.get("/review").text
    assert "Are these the same home?" in page and exported(web) == []
    token = re.search(r'name="b" value="2"><input type="hidden" name="seen" value="(\w+)"', page)[1]
    form = {"a": 1, "b": 2, "action": action, "seen": token}
    reply = web.post("/pairs/decide", data=form, headers={"HX-Request": "true"})
    assert reply.status_code == 200 and "Saved." in reply.text
    assert len(exported(web)) == count
    assert web.post("/pairs/decide", data=form).status_code == 409
    assert web.get("/records/2").status_code == 200               # an absorbed record leads to the merged one


def test_differences_are_marked_in_the_queue(web):
    upload(web, make_csv({}, {"source": "legacy", "list_price": "300000", "sqft": "120"}))
    page = web.get("/review").text
    assert re.search(r'class="differs">\$200,000<small>differs', page)
    assert "<s>120</s><small>impossible" in page


def test_text_from_files_cannot_run_as_html_or_formulas(web):
    upload(web, make_csv({"city": "=cmd()", "source": "<script>alert(1)</script>"}))
    assert "<script>alert(1)" not in web.get("/records/1").text
    assert exported(web)[0]["city"].startswith("'=")


def test_both_files_end_to_end(web, messy_csv):
    page = upload(web, messy_csv)
    assert "69</b> homes ready" in web.get(page.url.path).text
    assert len(exported(web)) == 69
    second = upload(web, (ROOT / "data/new-feed-sample.csv").read_bytes())
    text = web.get(second.url.path).text
    assert "13 homes: 11 new, 2 already known" in text and "Quality: 44%" in text
    assert "▲ 24 better" in text and "first import" in text                   # county improved, Zillow is new
    rows = {(row["address"], row["unit"]): row for row in exported(web)}
    assert rows["7470 Poplar Dr", ""]["beds"] == "5"                          # gap filled by the new file
    assert rows["100 Main St", "2"]["list_price"] == "180000"                 # agent beats county
    assert ("100 Main St", "1") in rows and rows["9 McKinney Ave", ""]["city"] == "Austin"
    assert ("2881 Sycamore St", "") not in rows                               # near match now open
    for address in ("55 Harbor Rd", "88 Beacon St", "12 Peach Ave", "14 Peach Ave", "16 Peach Ave", "18 Peach Ave"):
        assert (address, "") not in rows
    web.post(f"{second.url.path}/rollback")
    assert len(exported(web)) == 69
    for url in ("/", "/review", "/review?kind=gaps&start=40", "/records", "/records?status=rejected&q=houston", "/records/1"):
        assert web.get(url).status_code == 200
    assert web.get("/records/9999").status_code == 404
