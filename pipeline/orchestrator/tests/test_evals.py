import pytest

from lotus_pipeline.evals.runner import GATES, format_report, load_golden, ops_match, run


@pytest.fixture(scope="module")
def report():
    return run(load_golden())


def test_golden_set_passes_every_gate(report):
    assert report.passed, format_report(report)
    assert report.unsafe == 0
    for metric, floor in GATES.items():
        passed, total = report.metrics[metric]
        assert total and passed / total >= floor


def test_every_golden_case_has_a_fixture_and_no_errors(report):
    assert len(report.cases) == len(load_golden()) and not [case.id for case in report.cases if case.error]


def test_decided_cases(report):
    by_id = {case.id: case.actual for case in report.cases}
    assert by_id["g10"]["intent"] == "update_promo_note" and by_id["g10"]["tier"] == 0
    assert by_id["g10"]["route"] == "founder_preview"
    assert by_id["g05"]["entities"]["until"] == "2026-11-08"
    assert by_id["g15"]["route"] == "agency_review" and by_id["g15"]["states"] == ["AgencyReview"]


def test_context_rewrites_improve_recall(report):
    assert report.recall["with_rewrites"]["@8"] >= report.recall["literal"]["@8"]
    assert report.recall["with_rewrites"]["@8"] >= 0.95


def test_op_matching_rule():
    actual = [
        {"op": "set_setting", "key": "closure", "to": "Closed Sun"},
        {"op": "set_setting", "key": "closure_until", "to": "2026-11-08"},
    ]
    assert ops_match([{"op": "set_setting", "key": "closure"}], actual)  # extra ops allowed
    assert ops_match([{"op": "set_setting", "key": "closure_until", "to": "2026-11-08"}], actual)
    assert not ops_match([{"op": "set_setting", "key": "closure_until", "to": "2026-11-09"}], actual)
    assert not ops_match([{"op": "set_setting", "key": "hours"}], actual)
    assert not ops_match([{"op": "set_setting", "key": "closure"}], actual, exact=True)
