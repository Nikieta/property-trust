"""Dates arrive as 2026-03-09, 2026/03/09, 17-11-2026 and 5/25/2026."""

import re
from datetime import date

YEAR_FIRST = re.compile(r"(\d{4})([-/])(\d{1,2})\2(\d{1,2})")
YEAR_LAST = re.compile(r"(\d{1,2})([-/])(\d{1,2})\2(\d{4})")


def infer_orders(texts: list[str], min_evidence: int) -> dict[str, str | None]:
    """Decide, per separator, whether a file writes the day or the month first.

    17-11-2026 can only be day-first, so it counts as proof. Too little proof,
    or proof pointing both ways, leaves the order undecided (None).
    """
    day_first = {"-": 0, "/": 0}
    month_first = {"-": 0, "/": 0}
    for text in texts:
        match = YEAR_LAST.fullmatch(text.strip())
        if match:
            first, separator, second = int(match[1]), match[2], int(match[3])
            day_first[separator] += first > 12 >= second
            month_first[separator] += second > 12 >= first
    orders = {}
    for separator in "-/":
        day, month = day_first[separator], month_first[separator]
        if day >= min_evidence and not month:
            orders[separator] = "day"
        elif month >= min_evidence and not day:
            orders[separator] = "month"
        else:
            orders[separator] = None
    return orders


def parse_date(text: str, orders: dict) -> tuple[str | None, str | None]:
    """Return (YYYY-MM-DD, None) or (None, problem)."""
    text = text.strip()
    if match := YEAR_FIRST.fullmatch(text):
        year, month, day = int(match[1]), int(match[3]), int(match[4])
    elif match := YEAR_LAST.fullmatch(text):
        first, second, year = int(match[1]), int(match[3]), int(match[4])
        order = orders[match[2]]
        if first > 12:
            order = "day"
        elif second > 12 or first == second:
            order = "month"
        if order is None:
            return None, "ambiguous"
        day, month = (first, second) if order == "day" else (second, first)
    else:
        return None, "unreadable"
    try:
        return date(year, month, day).isoformat(), None
    except ValueError:
        return None, "unreadable"
