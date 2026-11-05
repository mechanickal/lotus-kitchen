import pytest

from lotus_pipeline.catalog import (
    BAD_DATE,
    BAD_FORMAT,
    EMPTY,
    FORBIDDEN_CHARACTERS,
    HTML_NOT_ALLOWED,
    NOT_A_STRING,
    OUT_OF_RANGE,
    TOO_LONG,
    UNKNOWN_KEY,
    URL_NOT_ALLOWED,
    survives_sanitize_text_field,
)


def test_decided_settings_are_live(catalog):
    assert {"promo_lunch_note", "promo_brunch_note", "closure_until"} <= set(catalog.live_keys)
    assert catalog.settings["promo_lunch_note"].max_length == 60
    assert catalog.settings["promo_lunch_note"].default == "Mon–Fri, 11am–2pm. Main plus drink."
    assert catalog.settings["promo_brunch_note"].default == "Sat–Sun, 10am–2pm. Shared plates."
    assert catalog.settings["closure_until"].allow_empty and catalog.settings["closure_until"].default == ""
    assert catalog.settings["cta_url"].allowed_hosts == ("lotuskitchen.sg", "wa.me", "chope.co")


@pytest.mark.parametrize(
    "key, value, reason",
    [
        ("promo_lunch", "abc", BAD_FORMAT),
        ("promo_lunch", "12", BAD_FORMAT),
        ("promo_lunch", "12.5", BAD_FORMAT),
        ("promo_lunch", "-5.00", BAD_FORMAT),
        ("promo_lunch", "１２.００", BAD_FORMAT),  # full-width digits
        ("promo_lunch", "999.00", OUT_OF_RANGE),
        ("promo_lunch", "0.50", OUT_OF_RANGE),
        ("promo_lunch", 12.0, NOT_A_STRING),
        ("cta_url", "javascript:alert(1)", URL_NOT_ALLOWED),
        ("cta_url", "//evil.com", URL_NOT_ALLOWED),
        ("cta_url", "/\\evil.com", URL_NOT_ALLOWED),
        ("cta_url", "https://evil.com", URL_NOT_ALLOWED),
        ("cta_url", "http://chope.co/lotus", URL_NOT_ALLOWED),
        ("cta_url", "https://chope.co.evil.com/", URL_NOT_ALLOWED),
        ("cta_url", "https://evilchope.co/", URL_NOT_ALLOWED),
        ("cta_url", "https://chope.co@evil.com/", URL_NOT_ALLOWED),
        ("cta_url", "https://chope.co:8443/x", URL_NOT_ALLOWED),
        ("cta_url", "", URL_NOT_ALLOWED),
        ("hero_title", "<b>Winter</b>", HTML_NOT_ALLOWED),
        ("hours", "<script>alert(1)</script>", HTML_NOT_ALLOWED),
        ("hero_sub", "Lunch > dinner", HTML_NOT_ALLOWED),  # the plugin refuses any angle bracket
        ("hero_title", "A" * 41, TOO_LONG),
        ("promo_lunch_note", "x" * 61, TOO_LONG),
        ("hero_title", "", EMPTY),
        ("hero_title", "Line break", FORBIDDEN_CHARACTERS),
        ("closure_until", "2026-02-30", BAD_DATE),
        ("closure_until", "2026-13-01", BAD_DATE),
        ("closure_until", "26-11-08", BAD_DATE),
        ("closure_until", "2026-11-8", BAD_DATE),
        ("closure_until", "8 Nov 2026", BAD_DATE),
        ("admin_email", "x@example.com", UNKNOWN_KEY),
    ],
)
def test_invalid_values_are_rejected(catalog, key, value, reason):
    assert reason in catalog.validate(key, value)


@pytest.mark.parametrize(
    "key, value",
    [
        ("promo_lunch", "12.00"),
        ("promo_brunch", "1.40"),
        ("promo_lunch", "200.00"),
        ("cta_url", "/book/"),
        ("cta_url", "https://chope.co/lotus"),
        ("cta_url", "https://book.chope.co/lotus"),
        ("cta_url", "https://wa.me/6512345678"),
        ("closure_until", "2026-11-08"),
        ("closure_until", ""),
        ("closure", ""),
        ("promo_lunch_note", "Mon–Fri, 11:30am–2:30pm. Main plus drink."),
        ("hero_title", "Winter Warmers & More"),
    ],
)
def test_valid_values_pass(catalog, key, value):
    assert catalog.validate(key, value) == []


def test_compact_catalog_lists_every_live_key(catalog):
    compact = catalog.compact()
    for key in catalog.live_keys:
        assert f"- {key}:" in compact
    assert "always reviewed by agency staff when external" in compact


@pytest.mark.parametrize(
    "value, kept",
    [
        ("Weekday lunch at Lotus Kitchen: hawker favourites, refined.", True),
        ("Save 20% on lunch", True),
        ("Autumn  lunch", False),  # WordPress collapses repeated spaces
        (" Autumn lunch", False),  # ...trims edge spaces
        ("Autumn lunch ", False),
        ("Save 20%ab today", False),  # ...and strips percent-encoded octets
    ],
)
def test_sanitize_text_field_mirror(value, kept):
    assert survives_sanitize_text_field(value) is kept
