"""Clean one row on its own. The raw row is never changed; we return a new cleaned copy.

Rule of thumb: fix only when there is one safe answer. Otherwise leave the value
empty and record the problem. Never guess.
"""

import re
from dataclasses import asdict, dataclass, field
from datetime import date
from difflib import SequenceMatcher

from .csv_reader import CsvFile
from .dates import infer_orders, parse_date
from .rules import FIELDS, NUMBER_FIELDS
from .states import state_code, zip_fits_state

DIRECTIONS = {
    "n": "N", "s": "S", "e": "E", "w": "W", "ne": "NE", "nw": "NW", "se": "SE", "sw": "SW",
    "north": "N", "south": "S", "east": "E", "west": "W",
}
UNIT = re.compile(r"\s(?:(?:apt|apartment|unit|suite|ste)\s*#?|#)\s*(\w[\w-]*)$", re.I)
NUMBER = re.compile(r"(-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)([km])?")
UNIT_WORDS = {
    "sqft": r"\s*(sq\.?\s*ft\.?|sf|square feet)$", "lot_sqft": r"\s*(sq\.?\s*ft\.?|sf|square feet)$",
    "beds": r"\s*(beds?|br|bd)$", "baths": r"\s*(baths?|ba)$",
}
PROBLEM_REASONS = {
    "missing": "The text means blank.",
    "incomplete": "Digits are missing and we can't know which.",
    "impossible": "Outside the limits in rules.yaml.",
    "unreadable": "We couldn't read this without guessing.",
    "ambiguous": "Could be day-first or month-first, and the file doesn't prove which.",
    "future": "A listing date can't be later than the import.",
}


@dataclass
class Cell:
    raw: str
    value: str | int | float | None = None
    problem: str | None = None      # a key of PROBLEM_REASONS
    hint: str | None = None         # shown to a person, never applied automatically


@dataclass
class CleanRow:
    source: str = ""
    address: str = ""
    unit: str = ""
    city: str = ""
    state: str = ""
    zip4: str | None = None
    city_suggestion: str | None = None
    reject_reason: str | None = None
    cells: dict[str, Cell] = field(default_factory=dict)
    changes: list[dict] = field(default_factory=list)
    # Filled in when the row is loaded from the database.
    id: int = 0
    batch_id: int = 0
    sequence: int = 0
    # The city as it arrived, kept when a person corrects it so the key never changes.
    arrived_city: str = ""

    @property
    def key(self) -> str:
        """Identifies the home this row describes, using only the row itself. Decisions are stored against it."""
        return f"{self.address}|{self.unit}|{self.arrived_city or self.city}|{self.state}".lower()

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "CleanRow":
        cells = {name: Cell(**cell) for name, cell in data["cells"].items()}
        return cls(**{**data, "cells": cells})


def similar(a: str, b: str) -> float:
    return SequenceMatcher(None, a.lower(), b.lower(), autojunk=False).ratio()


def clean_file(file: CsvFile, rules: dict, today: date) -> list[CleanRow]:
    dates = [row["values"][file.columns["listed_date"]] for row in file.rows] if "listed_date" in file.columns else []
    orders = infer_orders(dates, rules["imports"]["min_date_evidence"])
    cleaned = []
    for row in file.rows:
        raw = {name: row["values"][header] for name, header in file.columns.items()}
        cleaned.append(clean_row(raw, rules, orders, today, row["malformed"]))
    return cleaned


def clean_row(raw: dict, rules: dict, orders: dict, today: date, malformed: str | None = None) -> CleanRow:
    def text(name: str) -> str:
        value = " ".join(raw.get(name, "").split())
        return "" if value.lower() in rules["blank_words"] else value

    row = CleanRow()

    def log(name: str, new, rule: str, reason: str) -> None:
        old = raw.get(name, "")
        if old != str(new):
            row.changes.append({"field": name, "old": old, "new": str(new), "rule": rule, "reason": reason})

    source = text("source")
    row.source = rules["source_aliases"].get(source.lower().replace("_", " "), source or "Unknown")
    if malformed:
        row.reject_reason = malformed
        return row
    log("source", row.source, "source.name", "One name per source.")

    # Who is this row about? Without that, it can't be used at all.
    address, unit = clean_address(text("address"), rules)
    column_unit = clean_unit(text("unit"))
    state = state_code(text("state"))
    if not address:
        row.reject_reason = "No house number and street, so we can't tell which home this is."
    elif unit and column_unit and unit != column_unit:
        row.reject_reason = f"The address says unit {unit} but the unit column says {column_unit}."
    elif not state:
        row.reject_reason = "The state is missing or isn't a US state."
    elif not text("city"):
        row.reject_reason = "The city is missing, so we can't tell which home this is."
    if row.reject_reason:
        return row

    row.address, row.unit, row.state = address, unit or column_unit, state
    row.city, row.city_suggestion = clean_city(text("city"), state, rules)
    log("address", address, "address.format", "Standard capitals, spacing and street ending. Any unit is stored separately.")
    if row.unit:
        log("unit", row.unit, "unit.format", "Unit stored on its own, without words like Apt.")
    log("city", row.city, "city.format", "Standard capitals and spacing, or a spelling listed in rules.yaml.")
    log("state", state, "state.format", "Two capital letters.")

    row.cells["zip"], row.zip4 = clean_zip(raw.get("zip", ""), text("zip"), state)
    for name in ("property_type", "status"):
        row.cells[name] = clean_choice(raw.get(name, ""), text(name), rules[f"{name}_aliases"])
    for name in NUMBER_FIELDS:
        row.cells[name] = clean_number(raw.get(name, ""), text(name), name, rules)
    row.cells["listed_date"] = clean_listed_date(raw.get("listed_date", ""), text("listed_date"), orders, today)

    for name in FIELDS:
        cell = row.cells[name]
        if cell.problem:
            wrong_state = name == "zip" and cell.problem == "impossible"
            reason = f"This ZIP isn't in {state}." if wrong_state else PROBLEM_REASONS[cell.problem]
            log(name, "", f"{name}.{cell.problem}", f"Not used. {reason}")
        elif name in NUMBER_FIELDS and same_number(cell):
            continue  # "3.0" and "3" are the same number
        else:
            log(name, cell.value, f"{name}.format", "Same value, written the standard way.")
    return row


def same_number(cell: Cell) -> bool:
    try:
        return float(cell.raw) == cell.value
    except ValueError:
        return False


def fix_case(word: str) -> str:
    """Fix ALL CAPS and all lower case, but leave mixed case such as McKinney alone."""
    return word.capitalize() if word.isupper() or word.islower() else word


def clean_unit(text: str) -> str:
    match = UNIT.search(f" {text}")
    return (match[1] if match else text).upper()


def clean_address(text: str, rules: dict) -> tuple[str, str]:
    """Return (street address, unit). The address is empty if there is no house number."""
    text = " ".join(re.sub(r"[.,]", " ", text).split())
    if not re.match(r"\d+[a-z]?(-\w+)?\s+\S", text, re.I):
        return "", ""
    unit = ""
    if match := UNIT.search(text):
        text, unit = text[: match.start()], match[1].upper()
    words = text.split()
    last = len(words) - 1
    for i, word in enumerate(words):
        if i == last and i > 1 and word.lower() in rules["street_suffixes"]:
            words[i] = rules["street_suffixes"][word.lower()]
        elif i == 1 and last >= 3 and word.lower() in DIRECTIONS:
            words[i] = DIRECTIONS[word.lower()]  # "12 North Elm St", but not "12 North St"
        else:
            words[i] = fix_case(word)
    return " ".join(words), unit


def clean_city(text: str, state: str, rules: dict) -> tuple[str, str | None]:
    """Return (city, suggestion). A suggestion means it looks misspelled and a person should confirm."""
    known = rules["known_cities"].get(state, [])
    for city in known:
        if city.lower() == text.lower():
            return city, None
    alias = rules["city_aliases"].get(text.lower())
    if alias in known:
        return alias, None
    city = " ".join(fix_case(word) for word in text.split())
    close = [name for name in known if similar(name, city) >= rules["review"]["similar_name"]]
    return city, (close[0] if close else None)


def clean_zip(raw: str, text: str, state: str) -> tuple[Cell, str | None]:
    if not text:
        return Cell(raw, problem="missing"), None
    if match := re.fullmatch(r"(\d{5})(?:-?(\d{4}))?", text):
        if not zip_fits_state(match[1], state):
            return Cell(raw, problem="impossible"), None
        return Cell(raw, match[1]), match[2]
    if re.fullmatch(r"\d{1,4}", text):
        # Spreadsheets drop the first zero of ZIPs like 02139. Likely, but not certain.
        padded = f"0{text}"
        hint = padded if len(padded) == 5 and zip_fits_state(padded, state) else None
        return Cell(raw, problem="incomplete", hint=hint), None
    return Cell(raw, problem="unreadable"), None


def clean_choice(raw: str, text: str, choices: dict) -> Cell:
    if not text:
        return Cell(raw, problem="missing")
    value = choices.get(text.lower())
    return Cell(raw, value) if value else Cell(raw, problem="unreadable")


def clean_number(raw: str, text: str, name: str, rules: dict) -> Cell:
    if not text:
        return Cell(raw, problem="missing")
    text = text.lower()
    if name in UNIT_WORDS:
        text = re.sub(UNIT_WORDS[name], "", text)
    match = NUMBER.fullmatch(re.sub(r"^(-?)\$\s*", r"\1", text))
    if not match or (match[2] and name in ("beds", "baths", "year_built", "days_listed")):
        return Cell(raw, problem="unreadable")
    value = round(float(match[1].replace(",", "")) * {"k": 1_000, "m": 1_000_000}.get(match[2], 1), 2)
    limit = rules["limits"][name]
    whole_only = name in ("beds", "year_built", "days_listed")
    if not limit["min"] <= value <= limit["max"] or (whole_only and value % 1):
        return Cell(raw, problem="impossible")
    return Cell(raw, int(value) if value % 1 == 0 else value)


def clean_listed_date(raw: str, text: str, orders: dict, today: date) -> Cell:
    if not text:
        return Cell(raw, problem="missing")
    value, problem = parse_date(text, orders)
    if value and value > today.isoformat():
        value, problem = None, "future"
    return Cell(raw, value, problem)
