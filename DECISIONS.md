# Decisions

## Fixed, flagged or rejected

The test: is there only one safe answer?

| What happens | When |
|---|---|
| **Fixed** automatically | Capitals, spaces, street endings, listed misspellings, `$` and `sqft` text, date formats. Repeat rows are merged. Blanks are filled when other rows for the same home have the value |
| **Flagged** for a person | A missing or unusable ZIP, property type, beds, baths or square feet, or a blank price, with nothing to fill it from. Prices more than 5% apart. A price far from the after-repair estimate. A likely city misspelling. Homes that nearly match |
| **Rejected** | No house number, city or valid state. Two different units in one row. The wrong number of columns. An impossible price with no usable price from another row |

- Impossible values, such as a $12 price, are dropped, but the rest of the row is kept. In the challenge file, the row with a $12 price for 2952 Hickory Ct is the only one that knows its bath count.
- A four-digit ZIP is never completed. We'd be guessing the missing digit.
- Flagged records stay out of the export until someone settles them.
- Listing dates never hold a record back. In the challenge file every repeated home has different dates, so we use the earliest usable one and show a warning.

## Same home or not

- **Merge:** same address, unit and state, plus the same city or the same ZIP.
- **Ask:** a small difference in the street name, street type or city, or only one of the two has a unit.
- **Never merge:** different units, even if a person links both to the plain address.
- The file's own `id` column is ignored. In the challenge file, 20 ids are shared by different homes.
- 29 groups of different addresses have identical details. They're listed for information only, because holding them would block nearly every home.

## Which source wins

A source only wins if its value is usable. A blank never beats a real value.

| Fields | Order |
|---|---|
| ZIP, property type, beds, baths, size, year, lot | County, then partner or agent, manual, legacy |
| Price, estimates, days listed, status | Partner or agent, then manual, legacy, county |

- **House facts:** the county order is a judgment, not something the data proves. Usable values never disagree on these fields in the challenge file. County also has the most blank beds.
- **Price:** three homes had real price disagreements, and county was the odd one out in all three. That's a small sample, but asking prices also aren't something counties normally record.
- **Newest:** this means the last import published, not the listing date, because the dates can't be trusted. If partner and agent disagree within one import, a person decides.
- **People win over rules.** If newer data then shows a value the person never saw, their answer stays but the question reopens.

## Safe imports

- Every file is previewed first. Nothing counts until it's published.
- An import is held if required columns are missing or more than 25% of its rows are rejected. Too many rejections can be overridden with a written reason. Missing columns can't.
- The same file can't be active twice. Rollback removes an import but keeps its raw rows and all decisions, so those decisions apply again if the file comes back.

## Quality score

**The percentage of incoming rows we could use without a person doing anything.** Automatic fixes count as usable. Rows waiting for a decision and rejected rows don't. The challenge file scores 71% (132 of 187).

- Earlier human decisions don't raise the score, so it measures the feed and not our effort.
- It depends partly on other rows: a blank that another source can fill still counts as usable. Field completeness, shown next to it, only looks at what arrived.
- The score is frozen when an import is published.
- A source with only a few rows can swing a lot from one import to the next.

## Known limits

- **Two databases.** SQLite on your own computer keeps setup to one command. The hosted site uses Postgres because Vercel, chosen for its free plan, doesn't keep files. All tests pass on both, and the differences are kept in one file, `app/db.py`.
- **No passwords.** Names are typed in and not verified. Anyone with the link can change the data, so add a login before putting real data online.
- Files are limited to 4 MB, because Vercel refuses larger uploads. Records are rebuilt on every page view, which is fine for thousands of rows but not for hundreds of thousands.
- An address cell containing the whole address, with city and ZIP, isn't split up.
- Typos in the house number aren't caught, because neighbours look the same.
- ZIPs are checked against the state, not the city or street.
- Undo clears every decision on a record, not just the last one.
- Only cities listed in `rules.yaml` get spelling help. Other cities are accepted as typed.
