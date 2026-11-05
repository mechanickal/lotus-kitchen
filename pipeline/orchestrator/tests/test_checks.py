"""Deterministic preview and smoke checks, compared the way WordPress renders pages."""

from datetime import date

from lotus_pipeline.checks import meta_description, preview_checks, smoke_checks

TODAY = date(2026, 11, 5)


def _op(key, frm, to):
    return {"op": "set_setting", "key": key, "from": frm, "to": to}


def test_meta_description_is_read_decoded():
    # esc_attr() writes ' as &#039;; html.escape() would write &#x27;. Both must compare equal.
    page = '<head><meta name="description" content="Lotus Kitchen&#039;s lunch &amp; more"></head>'
    assert meta_description(page) == "Lotus Kitchen's lunch & more"
    assert meta_description("<head><title>x</title></head>") is None


def test_preview_passes_when_the_new_price_already_appears_elsewhere(catalog, wp):
    # Lunch moves to $14, the brunch price: the live page showing "$14" is not a leak.
    staged = wp.stage_changeset("cr_same_price", [_op("promo_lunch", "10.00", "14.00")])
    checks, _ = preview_checks(wp, staged.preview_url, staged.ops, catalog, TODAY, {})
    assert all(check.passed for check in checks), checks


def test_preview_flags_a_live_site_that_no_longer_matches_the_plan(catalog, site, wp):
    staged = wp.stage_changeset("cr_drifted", [_op("promo_lunch", "10.00", "12.00")])
    site.option["promo_lunch"] = "11.00"
    checks, _ = preview_checks(wp, staged.preview_url, staged.ops, catalog, TODAY, {})
    assert {check.id: check.passed for check in checks}["D4_live_site_unchanged"] is False


def test_preview_text_with_repeated_spaces_still_matches(catalog, wp):
    staged = wp.stage_changeset("cr_spaces", [_op("hero_title", "Autumn Feast", "Winter  Warmers")])
    checks, _ = preview_checks(wp, staged.preview_url, staged.ops, catalog, TODAY, {})
    assert all(check.passed for check in checks), checks


def test_smoke_checks_need_the_value_stored_and_shown(catalog, site, wp):
    op = _op("promo_lunch", "10.00", "12.00")
    assert not all(check.passed for check in smoke_checks(wp, [op], catalog, TODAY, {}))
    site.option["promo_lunch"] = "12.00"
    assert all(check.passed for check in smoke_checks(wp, [op], catalog, TODAY, {}))
