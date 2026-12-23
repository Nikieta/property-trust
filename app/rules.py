"""Load rules.yaml and complain clearly if someone has broken it."""

from pathlib import Path

import yaml

NUMBER_FIELDS = [
    "beds", "baths", "sqft", "year_built", "lot_sqft", "list_price",
    "arv_estimate", "repair_estimate", "rent_estimate_monthly", "days_listed",
]
# Fields compared across rows. Address, unit, city and state identify the home instead.
FIELDS = ["zip", "property_type", *NUMBER_FIELDS, "status", "listed_date"]
# A record can't be exported until each of these has a value or a person confirms it is unknown.
REQUIRED_FIELDS = ["zip", "property_type", "beds", "baths", "sqft", "list_price"]

LABELS = {
    "zip": "ZIP", "sqft": "Square feet", "lot_sqft": "Lot size", "arv_estimate": "After-repair estimate",
    "rent_estimate_monthly": "Monthly rent estimate",
}


def label(field: str) -> str:
    return LABELS.get(field, field.replace("_", " ").capitalize())


class RulesError(Exception):
    pass


def load_rules(path: Path) -> dict:
    try:
        rules = yaml.safe_load(path.read_text(encoding="utf-8"))
        _check(rules)
    except yaml.YAMLError as error:
        raise RulesError(f"{path.name} isn't valid YAML: {error}") from error
    except (KeyError, TypeError, AttributeError) as error:
        raise RulesError(f"{path.name} has a missing or misshapen section: {error!r}") from error

    for section in ("city_aliases", "source_aliases", "property_type_aliases", "status_aliases", "street_suffixes"):
        rules[section] = {str(key).lower(): value for key, value in rules[section].items()}
    rules["blank_words"] = {str(word).lower() for word in rules["blank_words"]} | {""}
    return rules


def _check(rules: dict) -> None:
    def need(condition: bool, message: str) -> None:
        if not condition:
            raise RulesError(f"rules.yaml: {message}")

    for field in NUMBER_FIELDS:
        limit = rules["limits"][field]
        need(limit["min"] < limit["max"], f"limits for {field}: min must be below max.")
    arv = rules["review"]["price_to_arv"]
    need(arv["min"] < arv["max"], "price_to_arv: min must be below max.")
    need(rules["review"]["price_gap_percent"] >= 0, "price_gap_percent can't be negative.")
    need(0 < rules["review"]["similar_name"] <= 1, "similar_name must be between 0 and 1.")
    need(0 <= rules["imports"]["max_rejected_percent"] <= 100, "max_rejected_percent must be 0 to 100.")
    need(rules["imports"]["min_date_evidence"] >= 1, "min_date_evidence must be at least 1.")

    ranked = [field for group in rules["source_priority"].values() for field in group["fields"]]
    for field in FIELDS:
        if field != "listed_date":
            need(ranked.count(field) == 1, f"{field} must appear in exactly one source_priority group.")
    for column in rules["required_columns"]:
        need(column in rules["column_names"], f"required column {column} has no column_names entry.")
    for section in ("known_cities", "city_aliases", "source_aliases", "property_type_aliases",
                    "status_aliases", "street_suffixes", "blank_words"):
        need(bool(rules[section]), f"{section} is empty.")


def source_ranks(rules: dict, field: str) -> dict[str, int]:
    """Lower is better. Sources on the same level share a rank."""
    for group in rules["source_priority"].values():
        if field in group["fields"]:
            return {
                name: rank
                for rank, entry in enumerate(group["order"])
                for name in (entry if isinstance(entry, list) else [entry])
            }
    return {}
