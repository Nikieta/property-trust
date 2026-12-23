"""Starts the app. Vercel and run.sh both load `app` from here."""

import os
from pathlib import Path

from app.main import create_app

ROOT = Path(__file__).parent

if os.environ.get("DATABASE_URL"):
    database = os.environ["DATABASE_URL"]      # hosted: Postgres
elif os.environ.get("VERCEL"):
    database = None                            # hosted, but no database yet: pages explain what to do
else:
    database = Path(os.environ.get("DB_PATH", ROOT / "property-trust.db"))

app = create_app(database, ROOT / "rules.yaml")
