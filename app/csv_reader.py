"""Read a CSV exactly as it arrived and work out which column is which."""

import csv
import hashlib
import io
import json
import re
from dataclasses import dataclass


class CsvError(Exception):
    """The file can't be read at all, so nothing is stored."""


@dataclass
class CsvFile:
    rows: list[dict]            # {"line": 2, "values": {original header: text}, "malformed": reason or None}
    columns: dict[str, str]     # our field name -> the file's own header
    ignored: list[str]          # headers we don't use (kept in the raw rows)
    missing: list[str]          # required fields with no matching column
    content_hash: str


def _simplify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()


def read_csv(content: bytes, rules: dict) -> CsvFile:
    if b"\0" in content:
        raise CsvError("This doesn't look like a CSV file. Save it as CSV and try again.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("cp1252", errors="replace")  # what older Excel versions write
    try:
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        lines = [(reader.line_num, cells) for cells in reader if any(cell.strip() for cell in cells)]
    except csv.Error as error:
        raise CsvError(f"The file is broken near line {reader.line_num}: {error}.") from error
    if len(lines) < 2:
        raise CsvError("The file needs a header row and at least one data row.")

    header = [name.strip() or f"(blank column {i})" for i, name in enumerate(lines[0][1], start=1)]
    repeated = sorted({name for name in header if header.count(name) > 1})
    if repeated:
        raise CsvError(f"These column names appear twice: {', '.join(repeated)}.")
    columns, ignored = _match_columns(header, rules)

    rows = []
    for line, cells in lines[1:]:
        malformed = None
        if len(cells) != len(header):
            malformed = f"The row has {len(cells)} columns but the header has {len(header)}."
        values = dict(zip(header, cells + [""] * len(header)))
        if len(cells) > len(header):
            values["(extra columns)"] = " | ".join(cells[len(header):])
        rows.append({"line": line, "values": values, "malformed": malformed})

    # Hash the contents, not the bytes, so re-saving with other line endings is still the same file.
    fingerprint = json.dumps([header, [cells for _, cells in lines[1:]]])
    return CsvFile(
        rows=rows, columns=columns, ignored=ignored,
        missing=[field for field in rules["required_columns"] if field not in columns],
        content_hash=hashlib.sha256(fingerprint.encode()).hexdigest(),
    )


def _match_columns(header: list[str], rules: dict) -> tuple[dict, list]:
    field_by_name = {}
    for field, names in rules["column_names"].items():
        for name in [field, *names]:
            field_by_name[_simplify(name)] = field
    columns, ignored = {}, []
    for name in header:
        field = field_by_name.get(_simplify(name))
        if field is None:
            ignored.append(name)
        elif field in columns:
            raise CsvError(f'"{columns[field]}" and "{name}" both look like the {field} column. Rename or remove one.')
        else:
            columns[field] = name
    return columns, ignored
