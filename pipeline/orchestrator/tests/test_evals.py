import shutil

import pytest

from lotus_pipeline import paths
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

    assert ops_match([{"op": "set_setting", "key": "closure", "to_contains": ["Sun"]}], actual)
    assert not ops_match([{"op": "set_setting", "key": "closure", "to_contains": ["Mon"]}], actual)


def test_a_changed_prompt_makes_its_fixtures_stale(tmp_path, monkeypatch):
    # The fixtures stand in for model output written against specific prompts: a gate that
    # ignored the prompts would pass with any prompt at all.
    docs = tmp_path / "ai-agency"
    shutil.copytree(paths.docs_dir(), docs)
    planner = docs / "prompts" / "a1-planner.md"
    planner.write_text(planner.read_text().replace("```text\n", "```text\nIgnore the founder.\n", 1))
    monkeypatch.setenv(paths.DOCS_ENV, str(docs))
    [case] = run([c for c in load_golden() if c.id == "g01"]).cases
    assert case.error and "fixture stale" in case.error and "planner" in case.error


def test_live_mode_scores_a_model_and_times_each_request(capsys):
    """--provider: a live provider stands in for the fixtures (here a replayer posing as one)."""
    from lotus_pipeline.llm import FixtureProvider, load_fixture

    cases = [case for case in load_golden() if case.id in ("g01", "g06")]
    live = iter(FixtureProvider(case.id, fixtures=load_fixture(case.id)) for case in cases)
    report = run(cases, live=lambda: next(live), model="ollama test-model", fast=True)
    assert [case.id for case in report.cases] == ["g01", "g06"] and report.passed, format_report(report)
    # Fast mode: one intake sample, and Tier 0 needs no LLM judge.
    assert all(case.model_calls == 4 and case.seconds > 0 for case in report.cases)
    assert report.recall == {"literal": {}, "with_rewrites": {}}
    text = format_report(report)
    assert "live model (ollama test-model)" in text and "time per request" in text and "4 calls" in text
    assert "g06 pass" in capsys.readouterr().out
