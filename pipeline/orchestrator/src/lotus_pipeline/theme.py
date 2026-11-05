"""Python mirror of the Lotus theme's display rules (functions.php).

QA and the post-publish smoke test need to know what a setting looks like on
the page ("12.00" renders as "$12"), and fake_wp renders pages with the same
rules, so both sides agree on what "the change is visible" means.
"""

from __future__ import annotations

import re
from datetime import date

from .catalog import Catalog

_PRICE = re.compile(r"([0-9]+)(?:\.([0-9]{1,2}))?")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
# Settings printed as visible text on the home page (closure only while active).
TEXT_SETTINGS = ("hero_title", "hero_sub", "cta_label", "hours", "address", "promo_lunch_note", "promo_brunch_note")
PRICE_SETTINGS = ("promo_lunch", "promo_brunch")


def price(value: str, default: str = "") -> str:
    """lotus_price(): "$12" for whole dollars, "$12.50" otherwise; invalid input shows the default."""
    for candidate in (value, default):
        match = _PRICE.fullmatch(candidate.strip())
        if match:
            dollars = match.group(1).lstrip("0") or "0"
            cents = (match.group(2) or "").ljust(2, "0")
            return f"${dollars}" if cents == "00" else f"${dollars}.{cents}"
    return ""


def closure_active(closure: str, until: str, today: date) -> bool:
    """closure_until is the last day shown (inclusive); empty or malformed means no expiry."""
    if not closure.strip():
        return False
    if not _DATE.fullmatch(until):
        return True
    try:
        last_day = date.fromisoformat(until)
    except ValueError:
        return True
    return today <= last_day


def visible_text(key: str, settings: dict[str, str], catalog: Catalog, today: date) -> str | None:
    """The text a reader sees for `key` on the home page, or None if it is not shown as text."""
    value = settings.get(key, "")
    if key in PRICE_SETTINGS:
        setting = catalog.live(key)
        return price(value, setting.default if setting else "")
    if key in TEXT_SETTINGS:
        return value or None
    if key == "closure" and closure_active(value, settings.get("closure_until", ""), today):
        return value
    return None
