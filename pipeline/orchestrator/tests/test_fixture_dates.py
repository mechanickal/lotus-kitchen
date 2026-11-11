"""Replaying recorded answers against a real site: dates already past move forward by whole weeks."""

from datetime import date

from lotus_pipeline.llm import load_fixture, roll_dates_forward


def test_g05_on_a_later_day_moves_to_the_next_sunday():
    fixture, days = roll_dates_forward(load_fixture("g05"), date(2026, 11, 11))
    assert days == 7
    [closure, until] = fixture["planner"][0]["ops"]
    assert until["to"] == "2026-11-15" and date(2026, 11, 15).weekday() == 6
    assert closure["to"] == "Closed Sun 15 Nov for a private event."
    assert all(sample["requests"][0]["entities"]["until"] == "2026-11-15" for sample in fixture["intake"])
    assert "2026-11-08" not in str(fixture) and "8 Nov" not in str(fixture).replace("18 Nov", "")


def test_dates_still_ahead_are_left_alone():
    original = load_fixture("g05")
    for today in (date(2026, 11, 5), date(2026, 11, 8)):  # recorded "now", and the last day itself
        fixture, days = roll_dates_forward(original, today)
        assert days == 0 and fixture is original


def test_all_dates_move_together_and_only_once():
    fixture = {"a": ["2026-11-01 (1 Nov)", "2026-11-08 (8 Nov)", "18 Nov stays", "2026-13-40 is not a date"]}
    moved, days = roll_dates_forward(fixture, date(2026, 11, 3))
    assert days == 7
    # 1 Nov lands on 8 Nov and 8 Nov on 15 Nov: neither is moved a second time.
    assert moved == {"a": ["2026-11-08 (8 Nov)", "2026-11-15 (15 Nov)", "18 Nov stays", "2026-13-40 is not a date"]}
