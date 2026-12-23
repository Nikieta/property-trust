"""Decide which rows describe the same home.

Same address and unit, in the same city or the same ZIP: merged.
Nearly the same: a person decides. Two different units: never merged.
"""

import re
from collections import defaultdict
from dataclasses import dataclass

from .cleaning import DIRECTIONS, CleanRow, similar
from .rules import source_ranks


class Group:
    """Rows believed to be one home."""

    def __init__(self, rows: list[CleanRow], rules: dict):
        self.rows = sorted(rows, key=lambda row: row.id)
        self.keys = {row.key for row in rows}
        self.units = {row.unit for row in rows if row.unit}
        self.cities = {row.city.lower() for row in rows}
        self.zips = {row.cells["zip"].value for row in rows} - {None}
        self.state = rows[0].state
        # Use the most common spelling. Ties go to a city we don't doubt, then the better source.
        ranks = source_ranks(rules, "zip")
        self.address = self._pick("address", ranks)
        self.city = self._pick("city", ranks)
        self.unit = next(iter(self.units), "")

    def _pick(self, name: str, ranks: dict) -> str:
        values = [getattr(row, name) for row in self.rows]

        def order(row: CleanRow):
            doubtful = name == "city" and row.city_suggestion is not None
            return doubtful, -values.count(getattr(row, name)), ranks.get(row.source, len(ranks)), row.id

        return getattr(min(self.rows, key=order), name)


@dataclass
class NearMatch:
    a: Group
    b: Group
    reason: str


def group_rows(rows: list[CleanRow], pair_decisions: list[dict], rules: dict) -> list[Group]:
    parent = {row.id: row.id for row in rows}

    def find(i: int) -> int:
        while parent[i] != i:
            i = parent[i]
        return i

    # Address, unit and state must match. Then sharing either a city or a ZIP is enough.
    first_seen: dict[tuple, int] = {}
    for row in rows:
        home = (row.address.lower(), row.unit, row.state)
        places = [("city", row.city.lower()), ("zip", row.cells["zip"].value)]
        for place in places:
            if place[1] is not None:
                other = first_seen.setdefault((*home, *place), row.id)
                parent[find(row.id)] = find(other)

    # Then merge the pairs a person said are the same home, unless that would join two units.
    for decision in pair_decisions:
        if decision["action"] == "same":
            joined = [row for row in rows if row.key in decision["keys"] or row.key in decision["other_keys"]]
            roots = {find(row.id) for row in joined}
            units = {row.unit for row in rows if find(row.id) in roots and row.unit}
            if len(units) <= 1:
                for root in roots:
                    parent[root] = min(roots)

    groups = defaultdict(list)
    for row in rows:
        groups[find(row.id)].append(row)
    return [Group(members, rules) for members in groups.values()]


def find_near_matches(groups: list[Group], pair_decisions: list[dict], rules: dict) -> list[NearMatch]:
    kept_apart = [d for d in pair_decisions if d["action"] == "different"]

    def decided(a: Group, b: Group) -> bool:
        return any(
            (a.keys & set(d["keys"]) and b.keys & set(d["other_keys"]))
            or (b.keys & set(d["keys"]) and a.keys & set(d["other_keys"]))
            for d in kept_apart
        )

    # Only homes with the same house number and state can be near matches.
    blocks = defaultdict(list)
    for group in groups:
        blocks[(group.state, group.address.split()[0].lower())].append(group)
    matches = []
    for block in blocks.values():
        for i, a in enumerate(block):
            for b in block[i + 1:]:
                reason = near_match_reason(a, b, rules)
                if reason and not decided(a, b):
                    matches.append(NearMatch(a, b, reason))
    return matches


def near_match_reason(a: Group, b: Group, rules: dict) -> str | None:
    if a.units and b.units and a.units != b.units:
        return None  # different units are different homes, however alike they look
    threshold = rules["review"]["similar_name"]
    same_place = bool(a.cities & b.cities or a.zips & b.zips)
    if a.address.lower() == b.address.lower():
        if same_place:
            return "Same address, but only one has a unit number."
        if similar(a.city, b.city) >= threshold:
            return "Same address, and the city names are nearly the same."
        return None
    if not same_place:
        return None
    name_a, name_b = _street_name(a.address, rules), _street_name(b.address, rules)
    if name_a == name_b:
        return "Same house number and street name, but a different street type or direction."
    # 115th and 116th look alike but are different streets.
    if not re.search(r"\d", name_a + name_b) and similar(name_a, name_b) >= threshold:
        return "Same house number, and the street names are nearly the same."
    return None


def _street_name(address: str, rules: dict) -> str:
    """'12 N Elm St' -> 'elm'"""
    words = address.split()[1:]
    if len(words) > 1 and words[-1] in rules["street_suffixes"].values():
        words = words[:-1]
    if len(words) > 1 and words[0] in DIRECTIONS.values():
        words = words[1:]
    return " ".join(words).lower()
