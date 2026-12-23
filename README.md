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
