# Property Trust

Takes messy property CSVs, fixes what is safe to fix, asks a person about the rest, and exports data you can trust. Every change is recorded.

## Run it

You need Python 3.11 or newer on a Mac or Linux.

```
./run.sh
```

The first run needs internet access to install a few Python packages. After that it runs on your computer alone. Open http://127.0.0.1:8000 and enter your name at the top. Everything you do is logged under that name.

Run the tests with `./run.sh test`.

## Try it

1. Upload `data/messy-properties.csv` and look at the preview.
2. Press **Publish**. Expect 187 rows, 120 homes: 69 ready, 46 needing a decision, 5 rejected.
3. Open **Review** and approve, edit or reject a record.
4. Upload `data/new-feed-sample.csv`. It has different column names and new kinds of errors. See how each source compares with last time.
5. Open a record to see its final values, sources, raw rows and history.
6. **Export CSV** gives you the ready records only.
7. Open an import and press **Roll back** to take it out.

## Put it online

`render.yaml` sets the app up on [Render](https://render.com) with a permanent disk for the database. In December 2026 that cost about $7.25 a month: $7 for the smallest paid plan and $0.25 for a 1 GB disk. Render's free plan can't have a disk, so it would lose the data.

1. Push this folder to a GitHub repo.
2. In Render, choose **New > Blueprint**, connect the repo and apply it.
3. When the deploy finishes, open the URL Render gives you and upload a file.
4. To check that data is kept, choose **Manual Deploy**, wait for it to finish, and confirm your import is still there.

Each push to the main branch redeploys the app. It is offline for a few seconds while that happens.

**Before you share the link:** there is no login, so anyone with the URL can upload, decide, roll back and export. Use made-up data only.

**Backups:** Render advises against restoring its disk snapshots for databases. To make a safe copy, open the service's **Shell** in Render and run this with a new file name each time:

```
python -c "import sqlite3; sqlite3.connect('/var/data/property-trust.db').execute(\"VACUUM INTO '/var/data/backup-1.db'\")"
```

The copy is on the same disk, so download it as well.

## How it works

```
CSV -> raw rows -> cleaned rows -> matched into homes -> final records -> export
       (never      (one row at     (same address,       (best value per
        changed)    a time)         unit, city or ZIP)    field + decisions)
```

Final records are never patched. They are rebuilt from the raw imports and the decisions people made. That is why preview, rollback and undo work the same way.

| File | What it does |
|---|---|
| `rules.yaml` | Limits, spellings, column names and source order. Made to be edited; restart afterwards |
| `app/csv_reader.py` | Reads the file and matches column names |
| `app/cleaning.py`, `dates.py`, `states.py` | Clean one row at a time |
| `app/matching.py` | Decides which rows are the same home |
| `app/merging.py` | Picks the final value for each field |
| `app/summary.py` | Problem counts and quality score |
| `app/store.py` | Database, staging, rollback and change log |
| `app/export.py` | Clean CSV |
| `app/main.py`, `app/templates/` | Web pages |

The data lives in `property-trust.db`. Set `DB_PATH`, `HOST` or `PORT` to change where it is stored or served.

The reasons behind the rules, and the known limits, are in [DECISIONS.md](DECISIONS.md).
