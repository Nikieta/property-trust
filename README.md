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

## Put it online for free

The site runs on [Vercel](https://vercel.com)'s free Hobby plan. Vercel doesn't keep files, so the data lives in a free [Neon](https://neon.com) Postgres database that you add from inside Vercel.

1. Sign in to Vercel with GitHub and choose the **Hobby** plan.
2. [Import this repo](https://vercel.com/new/import?s=https://github.com/Nikieta/property-trust), keep the suggested settings and press **Deploy**. The site will say that no database is connected yet.
3. In the project, open **Storage**, create a **Neon** database on the **Free** plan in **Washington, D.C. (US East)**, and connect it to the project. Keep the normal password login, not OIDC tokens.
4. Open **Deployments**, and choose **Redeploy** on the latest one. The app creates its own tables the first time it's opened.

After that, each push to the main branch updates the site and the data stays.

- **No login:** anyone with the URL can upload, decide, roll back and export. Use made-up data only.
- **Test branches:** if you connect the database to Vercel's preview deployments too, they may share the live data. Connect it to Production only.
- **Slow first visit:** after a quiet spell, the first page can take a few seconds.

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
| `app/store.py` | Staging, rollback, decisions and change log |
| `app/db.py` | Tables, and the few differences between SQLite and Postgres |
| `app/export.py` | Clean CSV |
| `app/main.py`, `app/templates/` | Web pages |
| `server.py` | Starts the app |

On your computer the data lives in one file, `property-trust.db`. Set `DB_PATH`, `HOST` or `PORT` to change where it is stored or served. If `DATABASE_URL` is set, the app uses that Postgres database instead.

To run the tests on Postgres too, set `TEST_DATABASE_URL` to a spare database: `TEST_DATABASE_URL=postgresql://... ./run.sh test`. Each test creates its own schema and leaves it there.

The reasons behind the rules, and the known limits, are in [DECISIONS.md](DECISIONS.md).
