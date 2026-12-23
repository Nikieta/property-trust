import csv
import io
import os
import uuid
from datetime import date
from pathlib import Path

import pytest

from app.cleaning import clean_file
from app.csv_reader import read_csv
from app.db import Postgres
from app.rules import load_rules

ROOT = Path(__file__).parent.parent
TODAY = date(2026, 12, 23)
BASE = {
    "address": "12 Elm St", "city": "Dallas", "state": "TX", "zip": "75236", "property_type": "Duplex",
    "beds": "3", "baths": "2", "sqft": "1500", "year_built": "1980", "lot_sqft": "5000",
    "list_price": "200000", "arv_estimate": "300000", "repair_estimate": "20000",
    "rent_estimate_monthly": "1800", "days_listed": "10", "status": "Active",
    "source": "Partner Feed", "listed_date": "2026-03-01",
}


@pytest.fixture(scope="session")
def rules():
    return load_rules(ROOT / "rules.yaml")


@pytest.fixture
def messy_csv():
    return (ROOT / "data/messy-properties.csv").read_bytes()


@pytest.fixture
def database(tmp_path):
    """An empty database: a SQLite file, or Postgres if TEST_DATABASE_URL is set.

    On Postgres each test gets its own new schema, so existing data is never touched.
    """
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        return tmp_path / "test.db"
    schema = f"test_{uuid.uuid4().hex}"
    conn = Postgres(url)
    conn.execute(f"CREATE SCHEMA {schema}")
    conn.close()
    return f"{url}?options=-csearch_path%3D{schema}"


def make_csv(*rows: dict) -> bytes:
    """Build a CSV where each row is a normal listing with a few values changed."""
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=[*BASE, "unit"], restval="")
    writer.writeheader()
    writer.writerows({**BASE, **row} for row in rows)
    return out.getvalue().encode()


def clean(rules, *rows: dict, sequence: int = 1, first_id: int = 1):
    cleaned = clean_file(read_csv(make_csv(*rows), rules), rules, TODAY)
    for i, row in enumerate(cleaned):
        row.id, row.sequence, row.batch_id = first_id + i, sequence, sequence
    return cleaned
