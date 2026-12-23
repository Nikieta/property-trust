"""The numbers on the import summary page."""

from .cleaning import CleanRow
from .merging import READY, REJECTED, REVIEW, Result, filled_gaps
from .rules import NUMBER_FIELDS, label

# The fields a listing is no use without. Completeness is shown for these.
KEY_FIELDS = ["zip", "beds", "baths", "sqft", "list_price"]


def percent(part: int, whole: int) -> int:
    return round(100 * part / whole) if whole else 0


def rejected_percent(rows: list[CleanRow], automatic: Result) -> float:
    """Share of rows the rules reject, either on their own or because the whole record is unusable."""
    status = _status_by_row(automatic)
    rejected = sum(bool(row.reject_reason) or status[row.id] == REJECTED for row in rows)
    return 100 * rejected / len(rows) if rows else 0


def summarize(rows: list[CleanRow], automatic: Result, actual: Result) -> dict:
    """Describe one import.

    automatic: records built by the rules alone. Used for the quality score, so
               earlier human work can't make a bad feed look good.
    actual:    records including human decisions. Used for what is still open.
    """
    status = _status_by_row(automatic)
    ids = {row.id for row in rows}
    usable = {row.id for row in rows if not row.reject_reason and status[row.id] == READY}
    touched = [record for record in actual.records if any(row.id in ids for row in record.rows)]
    placed = [row for row in rows if not row.reject_reason]

    sources = {}
    for source in sorted({row.source for row in rows}):
        sources[source] = _quality([row for row in rows if row.source == source], usable)
    return {
        "rows": len(rows),
        "rejected_rows": len(rows) - len(placed),
        "records": len(touched),
        "matched_existing": sum(any(row.id not in ids for row in record.rows) for record in touched),
        "repeats": len(placed) - len(touched),
        "status": {name: sum(record.status == name for record in touched) for name in (READY, REVIEW, REJECTED)},
        "fixed": _fixes(rows, touched, ids),
        "problems": _problems(placed, automatic, actual),
        "quality": _quality(rows, usable),
        "sources": sources,
    }


def _status_by_row(result: Result) -> dict[int, str]:
    return {row.id: record.status for record in result.records for row in record.rows}


def _quality(rows: list[CleanRow], usable: set[int]) -> dict:
    good = sum(row.id in usable for row in rows)
    complete = {
        name: percent(sum(not row.reject_reason and row.cells[name].value is not None for row in rows), len(rows))
        for name in KEY_FIELDS
    }
    return {"rows": len(rows), "usable": good, "score": percent(good, len(rows)), "complete": complete}


def _fixes(rows, touched, ids) -> dict[str, int]:
    tidied = sum(change["rule"].endswith((".format", ".name")) for row in rows for change in row.changes)
    filled = sum(
        row.cells[name].value is None
        for record in touched for name in filled_gaps(record) for row in record.rows if row.id in ids
    )
    ranked = sum(final.rule == "merge.priority" for record in touched for final in record.fields.values())
    return {"Values tidied": tidied, "Gaps filled from matching rows": filled, "Disagreements settled by source": ranked}


def _problems(rows: list[CleanRow], automatic: Result, actual: Result) -> list[dict]:
    """Rows affected on arrival, rows still waiting for a person, and rows whose home was rejected."""
    home_before = {row.id: record for record in automatic.records for row in record.rows}
    home_now = {row.id: record for record in actual.records for row in record.rows}

    def changed(*rules):
        return sum(any(change["rule"] in rules for change in row.changes) for row in rows)

    def has_issue(record, kinds=None, field=None):
        return any((not kinds or i.kind in kinds) and (not field or i.field == field) for i in record.issues)

    def open_now(row, **match):
        return home_now[row.id].status == REVIEW and has_issue(home_now[row.id], **match)

    table = [
        ("City names written differently", changed("city.format"), 0),
        ("Addresses written differently", changed("address.format"), 0),
        ("Numbers stored as text", changed(*(f"{name}.format" for name in NUMBER_FIELDS)), 0),
        ("Dates in mixed formats", changed("listed_date.format"), 0),
    ]
    for name in KEY_FIELDS:
        gaps = [row for row in rows if row.cells[name].value is None]
        table.append((f"{label(name)} missing or unusable", len(gaps), sum(open_now(row, field=name) for row in gaps),
                      sum(home_now[row.id].status == REJECTED for row in gaps)))
    bad_dates = [row for row in rows if row.cells["listed_date"].problem not in (None, "missing")]
    table.append(("Listing date unusable", len(bad_dates),
                  sum(home_now[row.id].fields["listed_date"].value is None for row in bad_dates)))
    asks = ("conflict", "contradicts", "suspicious", "spelling")
    table += [
        ("Repeat rows for the same home", len(rows) - len({id(home_now[row.id]) for row in rows}), 0),
        ("Disagreement or odd value needing a person", sum(has_issue(home_before[row.id], asks) for row in rows),
         sum(open_now(row, kinds=asks) for row in rows)),
        ("Possible duplicate needing a person", sum(bool(home_before[row.id].near) for row in rows),
         sum(bool(home_now[row.id].near) for row in rows)),
    ]
    return [{"name": name, "before": before, "after": after, "rejected": sum(rejected)}
            for name, before, after, *rejected in table if before or after]
