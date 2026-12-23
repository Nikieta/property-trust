"""Export finished records. Rejected and unresolved ones are left out."""

import csv
import io

from .merging import READY, Record
from .rules import FIELDS

COLUMNS = ["record_id", "address", "unit", "city", "state", *FIELDS, "price_source", "row_count", "confirmed_unknown"]


def export_csv(records: list[Record], numbers: dict[int, int]) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(COLUMNS)
    ready = [record for record in records if record.status == READY]
    for record in sorted(ready, key=lambda record: numbers[id(record)]):
        group, fields = record.group, record.fields
        unknown = [name for name, final in fields.items() if final.rule == "human" and final.value is None]
        writer.writerow(_safe(value) for value in [
            numbers[id(record)], group.address, group.unit, group.city, group.state,
            *(fields[name].value for name in FIELDS),
            ", ".join(fields["list_price"].sources), len(record.rows), ", ".join(unknown),
        ])
    return out.getvalue()


def _safe(value):
    """Stop spreadsheets from running text such as =HYPERLINK(...) as a formula."""
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value
