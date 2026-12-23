"""Turn cleaned rows plus human decisions into final records.

build() is a pure function: same rows and decisions in, same records out. That is
what makes preview, rollback and undo simple. Nothing is patched in place; we just
run it again with different inputs.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace

from .cleaning import CleanRow
from .matching import Group, NearMatch, find_near_matches, group_rows
from .rules import FIELDS, REQUIRED_FIELDS, label, source_ranks

READY, REVIEW, REJECTED = "ready", "review", "rejected"
PROBLEM_WORDS = {  # most serious first
    "impossible": "impossible", "incomplete": "incomplete", "unreadable": "unreadable",
    "ambiguous": "ambiguous", "future": "in the future", "missing": "missing",
}


@dataclass
class Final:
    """One field's final value and where it came from."""
    value: str | int | float | None
    rule: str
    reason: str
    sources: list[str] = field(default_factory=list)


@dataclass
class Issue:
    """Something only a person can settle."""
    field: str
    kind: str
    message: str
    suggestion: str | int | float | None = None
    evidence: list = field(default_factory=list)  # the usable values when the question was asked


@dataclass
class Record:
    group: Group
    fields: dict[str, Final]
    issues: list[Issue]
    warnings: list[str]
    status: str
    reject_reason: str | None
    near: list[NearMatch] = field(default_factory=list)

    @property
    def keys(self) -> set[str]:
        return self.group.keys

    @property
    def rows(self) -> list[CleanRow]:
        return self.group.rows

    @property
    def title(self) -> str:
        unit = f" Unit {self.group.unit}" if self.group.unit else ""
        return f"{self.group.address}{unit}, {self.group.city}, {self.group.state}"


@dataclass
class Result:
    records: list[Record]
    near_matches: list[NearMatch]
    lookalikes: list[list[Record]]

    def by_key(self) -> dict[str, Record]:
        return {key: record for record in self.records for key in record.keys}


def active_decisions(decisions: list[dict]) -> list[dict]:
    """Drop everything that was undone. Decisions are oldest first."""
    active: list[dict] = []
    for decision in decisions:
        if decision["action"] == "undo":
            keys = set(decision["keys"])
            active = [d for d in active if not keys & (set(d["keys"]) | set(d["other_keys"]))]
        else:
            active.append(decision)
    return active


def build(rows: list[CleanRow], decisions: list[dict], rules: dict) -> Result:
    decisions = active_decisions(decisions)
    pairs = [d for d in decisions if d["action"] in ("same", "different")]
    rows = _apply_city_decisions([row for row in rows if not row.reject_reason], decisions)

    groups = group_rows(rows, pairs, rules)
    records = [
        _build_record(group, [d for d in decisions if d not in pairs and group.keys & set(d["keys"])], rules)
        for group in groups
    ]
    near_matches = find_near_matches(groups, pairs, rules)
    record_by_group = {id(record.group): record for record in records}
    for match in near_matches:
        for group in (match.a, match.b):
            record = record_by_group[id(group)]
            record.near.append(match)
            if record.status == READY:
                record.status = REVIEW
    return Result(records, near_matches, _find_lookalikes(records))


def _apply_city_decisions(rows: list[CleanRow], decisions: list[dict]) -> list[CleanRow]:
    """Correcting a city can complete a match, so it happens before grouping."""
    cities = {key: d["value"] for d in decisions if d["action"] == "set" and d["field"] == "city" for key in d["keys"]}
    return [
        replace(row, city=cities[row.key], city_suggestion=None, arrived_city=row.city) if row.key in cities else row
        for row in rows
    ]


def _build_record(group: Group, decisions: list[dict], rules: dict) -> Record:
    chosen = {d["field"]: d for d in decisions if d["action"] == "set"}
    rejection = next((d for d in reversed(decisions) if d["action"] == "reject"), None)

    fields, issues = {}, []
    for name in FIELDS:
        final, issue, values = _resolve_field(name, group.rows, rules)
        if name in chosen:
            final, issue = _apply_choice(name, final, issue, values, chosen[name])
        fields[name] = final
        if issue:
            issues.append(issue)

    if "list_price" not in chosen and not any(issue.field == "list_price" for issue in issues):
        issues += _check_price_against_estimate(fields, rules)
    doubtful = next((row for row in group.rows if row.city_suggestion), None)
    if doubtful and doubtful.city == group.city:
        issues.append(Issue("city", "spelling", f'"{doubtful.city}" may be a misspelling of {doubtful.city_suggestion}.',
                            doubtful.city_suggestion, [doubtful.city]))

    # A price that can't be true, with nothing to replace it, makes the listing unusable.
    # A blank price is only a gap, so a person gets the chance to fill it.
    reason = None
    if rejection:
        reason = f"Rejected by {rejection['person']}: {rejection['note']}"
    elif any(issue.field == "list_price" and issue.kind == "impossible" for issue in issues):
        reason = "The price can't be true and no other row has a usable one."
    status = REJECTED if reason else REVIEW if issues else READY
    return Record(group, fields, issues, _date_warnings(group.rows), status, reason)


def usable_values(name: str, rows: list[CleanRow]) -> list:
    """The distinct values a person can see for a field. Saved with their decision as evidence."""
    if name == "city":
        return sorted({row.city for row in rows})
    return list(dict.fromkeys(row.cells[name].value for row in latest_per_source(name, rows)))


def latest_per_source(name: str, rows: list[CleanRow]) -> list[CleanRow]:
    """Each source speaks once, using its newest import with a usable value. So a new price replaces the old one."""
    by_source = defaultdict(list)
    for row in rows:
        if row.cells[name].value is not None:
            by_source[row.source].append(row)
    latest = []
    for own in by_source.values():
        newest = max(row.sequence for row in own)
        latest += [row for row in own if row.sequence == newest]
    return latest


def _resolve_field(name: str, rows: list[CleanRow], rules: dict) -> tuple[Final, Issue | None, list]:
    """Return the final value, a question for a person if there is one, and the distinct usable values."""
    if name == "listed_date":
        return _resolve_date(rows)
    candidates = latest_per_source(name, rows)
    values = usable_values(name, rows)

    if not values:
        final = Final(None, "none", "No row has a usable value.")
        return final, _gap_issue(name, rows) if name in REQUIRED_FIELDS else None, values

    if len(values) == 1:
        sources = sorted({row.source for row in candidates})
        gaps = sum(row.cells[name].value is None for row in rows)
        if gaps:
            reason = f"{gaps} of {len(rows)} rows had no usable value, and the rest agree."
            return Final(values[0], "merge.fill", reason, sources), None, values
        reason = "Only one row." if len(rows) == 1 else "All current rows agree."
        return Final(values[0], "merge.agree", reason, sources), None, values

    # Usable values disagree. Take the best-ranked source, then the newest import.
    ranks = source_ranks(rules, name)
    best = min(ranks.get(row.source, len(ranks)) for row in candidates)
    top = [row for row in candidates if ranks.get(row.source, len(ranks)) == best]
    newest = max(row.sequence for row in top)
    top = [row for row in top if row.sequence == newest]
    winners = {row.cells[name].value for row in top}
    said = "; ".join(f"{row.source}: {row.cells[name].value:,}" if isinstance(row.cells[name].value, (int, float))
                     else f"{row.source}: {row.cells[name].value}" for row in candidates)

    if len(winners) > 1:
        issue = Issue(name, "conflict", f"{label(name)} differs between equally trusted rows. {said}.", None, values)
        return Final(None, "none", "Waiting for a person."), issue, values
    winner = winners.pop()
    if name == "list_price":
        gap = (max(values) - min(values)) / min(values) * 100
        limit = rules["review"]["price_gap_percent"]
        if (max(values) - min(values)) * 100 > limit * min(values):
            message = f"Prices differ by {gap:.1f}%, over the {limit}% limit. {said}."
            return Final(None, "none", "Waiting for a person."), Issue(name, "conflict", message, winner, values), values
    sources = sorted({row.source for row in top})
    return Final(winner, "merge.priority", f"{sources[0]} ranks highest for this field. {said}.", sources), None, values


def _gap_issue(name: str, rows: list[CleanRow]) -> Issue:
    cells = [row.cells[name] for row in rows]
    kind = next(kind for kind in PROBLEM_WORDS if any(cell.problem == kind for cell in cells))
    arrived = sorted({cell.raw.strip() for cell in cells if cell.raw.strip()})
    seen = f' (arrived as "{", ".join(arrived)}")' if arrived else ""
    hint = next((cell.hint for cell in cells if cell.hint), None)
    return Issue(name, kind, f"{label(name)} is {PROBLEM_WORDS[kind]}{seen}.", hint)


def _resolve_date(rows: list[CleanRow]) -> tuple[Final, None, list]:
    """Listing dates are too unreliable to hold a record for. Use the earliest usable one and warn."""
    dated = [row for row in rows if row.cells["listed_date"].value]
    if not dated:
        return Final(None, "none", "No row has a usable value."), None, []
    values = sorted({row.cells["listed_date"].value for row in dated})
    sources = sorted({row.source for row in dated if row.cells["listed_date"].value == values[0]})
    rule, reason = ("merge.agree", "One usable date.") if len(values) == 1 else ("merge.earliest", "Earliest usable date.")
    return Final(values[0], rule, reason, sources), None, values


def _apply_choice(name: str, final: Final, issue: Issue | None, values: list, choice: dict):
    """A person's answer beats the rules. A value they never saw reopens the question."""
    value = choice["value"]
    unseen = [v for v in values if v not in choice["evidence"] and v != value]
    if value is None and unseen:
        return final, issue  # "unknown" gives way to real data
    note = f" Note: {choice['note']}" if choice["note"] else ""
    reason = f"{choice['person']} confirmed this is unknown.{note}" if value is None else f"Set by {choice['person']}.{note}"
    chosen = Final(value, "human", reason, [choice["person"]])
    if not unseen or name in ("listed_date", "days_listed"):
        return chosen, None
    message = f"{choice['person']} chose {value}, but newer data says {', '.join(map(str, unseen))}."
    return chosen, Issue(name, "contradicts", f"{label(name)}: {message}", value, values)


def _check_price_against_estimate(fields: dict[str, Final], rules: dict) -> list[Issue]:
    price, estimate = fields["list_price"].value, fields["arv_estimate"].value
    limits = rules["review"]["price_to_arv"]
    if price is None or estimate is None or limits["min"] <= price / estimate <= limits["max"]:
        return []
    message = (f"The price of {price:,} is {price / estimate:.2f} times the after-repair estimate of {estimate:,}. "
               "Check for a missing or extra digit.")
    return [Issue("list_price", "suspicious", message, price, [price])]


def _date_warnings(rows: list[CleanRow]) -> list[str]:
    warnings = []
    for row in rows:
        cell = row.cells["listed_date"]
        if cell.problem == "future":
            warnings.append(f"Listing date {cell.raw} was in the future when it arrived, so it wasn't used.")
        elif cell.problem in ("ambiguous", "unreadable"):
            warnings.append(f"Listing date {cell.raw} was {PROBLEM_WORDS[cell.problem]}, so it wasn't used.")
    different = {row.cells["listed_date"].value for row in rows} - {None}
    if len(different) > 1:
        warnings.append(f"The rows give {len(different)} different listing dates.")
    return warnings


def _find_lookalikes(records: list[Record]) -> list[list[Record]]:
    """Different addresses with identical details may be copies. A warning only: never merged, never held."""
    facts = ("property_type", "year_built", "lot_sqft", "arv_estimate", "repair_estimate", "rent_estimate_monthly")
    alike = defaultdict(list)
    for record in records:
        details = tuple(record.fields[name].value for name in facts)
        if None not in details:
            alike[(record.group.city, record.group.state, *details)].append(record)
    return [group for group in alike.values() if len(group) > 1]


def filled_gaps(record: Record) -> Counter:
    """How many blanks, per field, were filled from another row of the same home."""
    return Counter({
        name: sum(row.cells[name].value is None for row in record.rows)
        for name, final in record.fields.items() if final.rule == "merge.fill"
    })
