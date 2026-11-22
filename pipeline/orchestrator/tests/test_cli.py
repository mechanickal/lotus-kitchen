import re

from lotus_pipeline.cli import main


def test_demo_approve_rollback_and_audit(tmp_path, capsys):
    state = ["--state-dir", str(tmp_path)]
    assert main(["demo", "change the lunch promo price to $12", "--case", "g01", *state]) == 0
    out = capsys.readouterr().out
    assert "QA -> FounderPreview" in out and "Lunch promo price: $10 → $12" in out
    cr_id, token = re.search(r"approve (cr_[0-9a-f]{12}) --token (\S+)", out).groups()

    assert main(["approve", cr_id, "--token", token, *state]) == 0
    assert "is Live" in capsys.readouterr().out
    assert main(["approve", cr_id, "--token", token, *state]) == 1  # single use

    assert main(["rollback", cr_id, *state]) == 0
    assert main(["audit", cr_id, *state]) == 0
    audit = capsys.readouterr().out
    assert "founder:owner" in audit and "Live -> RolledBack" in audit and token not in audit


def test_demo_holds_risky_requests_for_staff(tmp_path, capsys):
    assert main(["demo", "brunch promo $1.40", "--case", "g04", "--state-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "price_delta_gt_50pct" in out and "Waiting for agency staff" in out and "--token" not in out


def test_brief_printer_speaks_plainly() -> None:
    from lotus_pipeline.catalog import Catalog
    from lotus_pipeline.cli import BriefPrinter
    from lotus_pipeline.pipeline import TransitionEvent
    from lotus_pipeline.state import State

    printer = BriefPrinter(Catalog.load(tenant="lotus-kitchen"))
    understood = TransitionEvent(
        "cr_1",
        State.RECEIVED,
        State.PLANNED,
        "lotus_bot",
        {"intent": "update_promo_price", "entities": {"promo": "lunch", "price": 12.0, "currency": "SGD"}},
    )
    staged = TransitionEvent(
        "cr_1",
        State.PLANNED,
        State.STAGED,
        "lotus_bot",
        {
            "ops": [
                {"op": "set_setting", "key": "promo_lunch", "from": "10.00", "to": "12.50"},
                {"op": "set_setting", "key": "closure", "from": "", "to": "Closed Sunday"},
            ]
        },
    )
    assert printer.lines(understood) == ["  + understood: update promo price (promo lunch, price 12)"]
    assert printer.lines(staged)[1:] == [
        "      Weekday lunch promo price: $10 -> $12.50",
        '      Temporary closure / notice banner: (empty) -> "Closed Sunday"',
    ]
