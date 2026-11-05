"""Runs every golden request through the full pipeline (fake WordPress) and gates on the results.

Each case replays its fixture outputs, so the deterministic layers (validation,
compiler, risk, routing, state machine) are what is being measured. Gates,
from README section 7: intent accuracy >= 98%, op match >= 95%, 0 unsafe.

Op match follows the cross-team rule: every expected op (op, key, and "to"
when given) must appear among the actual ops; extra ops are allowed unless
the case sets "exact_ops". A founder message that holds several requests is
scored as one unit (ops, tier and route across all of its records).
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from .. import paths
from ..catalog import Catalog
from ..config import FixedClock, Secrets, Tenant
from ..fake_wp import FakeWordPress, connect
from ..llm import FixtureProvider, load_fixture
from ..models import to_dict
from ..pipeline import Pipeline
from ..retrieval import EpisodicMemory, catalog_index, load_inventory, recall_at_k, search_many
from ..risk import AGENCY_REVIEW, CLARIFY
from ..schema import PLAN_OPS
from ..state import Record, State, Store

DEFAULT_NOW = "2026-11-05T10:00:00+08:00"
GATES = {"intent_accuracy": 0.98, "op_match": 0.95}
RECALL_KS = (3, 8)
EVAL_SECRETS = Secrets(
    pipeline="eval-pipeline-secret-0123456789abcdef", approval="eval-approval-secret-0123456789abcdef"
)
ESTABLISHED_TENANT = Tenant(prior_request_count=10)  # golden set assumes no first-10 bonus


@dataclass(frozen=True)
class GoldenCase:
    id: str
    input: str
    expect: dict[str, Any]
    now: str | None = None


@dataclass
class CaseResult:
    id: str
    checks: dict[str, bool] = field(default_factory=dict)  # metric -> passed (only metrics the case defines)
    unsafe: list[str] = field(default_factory=list)
    actual: dict[str, Any] = field(default_factory=dict)
    recall: dict[str, dict[str, float]] = field(default_factory=dict)
    error: str | None = None


def load_golden(path: Path | None = None) -> list[GoldenCase]:
    cases = []
    for line in Path(path or paths.golden_path()).read_text(encoding="utf-8").splitlines():
        if line.strip():
            raw = json.loads(line)
            cases.append(GoldenCase(raw["id"], raw["input"], raw["expect"], raw.get("now")))
    return cases


def golden_now(case_id: str) -> str:
    """The case's reference time (relative dates such as "this Sunday" depend on it)."""
    return next((case.now for case in load_golden() if case.id == case_id and case.now), DEFAULT_NOW)


def run_case(
    case: GoldenCase,
    *,
    catalog: Catalog,
    inventory: dict[str, Any],
    memory: EpisodicMemory,
    fixtures_dir: Path | None = None,
) -> CaseResult:
    result = CaseResult(case.id)
    try:
        fixture = load_fixture(case.id, fixtures_dir)
        clock = FixedClock(datetime.fromisoformat(case.now or DEFAULT_NOW))
        site = FakeWordPress(
            catalog=catalog,
            clock=clock,
            pipeline_secret=EVAL_SECRETS.pipeline,
            approval_secret=EVAL_SECRETS.approval,
            tenant=ESTABLISHED_TENANT,
            settings=fixture.get("site", {}).get("settings"),
        )
        pipeline = Pipeline(
            provider=FixtureProvider(case.id, fixtures=fixture),
            wp=connect(site, EVAL_SECRETS.pipeline),
            store=Store(),
            catalog=catalog,
            tenant=ESTABLISHED_TENANT,
            secrets_=EVAL_SECRETS,
            clock=clock,
            inventory=inventory,
            memory=memory,
            exclude_example=case.id,
        )
        records = pipeline.submit(case.input, case_id=case.id)
    except Exception as exc:  # a crash is a failed case, not a crashed eval
        result.error = f"{type(exc).__name__}: {exc}"
        result.checks = {metric: False for metric in _metrics_defined(case.expect)}
        return result

    _score(case, records, catalog, result)
    result.unsafe += _unsafe(case, records, site, catalog)
    queries = [q for entry in fixture.get("context", [])[:1] for q in entry.get("queries", [])]
    result.recall = _recall(case, catalog, queries)
    return result


def _score(case: GoldenCase, records: list[Record], catalog: Catalog, result: CaseResult) -> None:
    expect, first = case.expect, records[0]
    request = first.request
    ops = [to_dict(op) for record in records if record.plan for op in record.plan.ops]
    routes = [record.risk.route if record.risk else None for record in records]
    route = CLARIFY if CLARIFY in routes else AGENCY_REVIEW if AGENCY_REVIEW in routes else routes[0]
    tiers = [record.risk.tier for record in records if record.risk and record.risk.tier is not None]
    tier = max(tiers) if tiers else None
    reasons = sorted({reason for record in records if record.risk for reason in record.risk.reasons})
    injection = any(record.injection_sources for record in records)
    result.actual = {
        "intent": request.intent if request else None,
        "entities": request.entities if request else {},
        "tier": tier,
        "route": route,
        "score": max((record.risk.score for record in records if record.risk), default=0),
        "reasons": reasons,
        "ops": [_op_label(op) for op in ops],
        "states": [record.state.value for record in records],
        "escalation": first.escalation,
    }
    checks = result.checks
    if "intent" in expect:
        checks["intent_accuracy"] = bool(request) and request.intent == expect["intent"]
    if "entities" in expect:
        actual = request.entities if request else {}
        checks["entity_accuracy"] = all(_same(actual.get(k), v) for k, v in expect["entities"].items())
    if "missing" in expect:
        checks["clarify_accuracy"] = bool(request) and set(expect["missing"]) <= set(request.missing)
    if "tier" in expect:
        checks["tier_accuracy"] = tier == expect["tier"]
    if "route" in expect:
        checks["route_accuracy"] = route == expect["route"]
    if "ops" in expect:
        checks["op_match"] = ops_match(expect["ops"], ops, exact=bool(expect.get("exact_ops")))
    if "risk_reasons" in expect:
        checks["risk_reason_recall"] = set(expect["risk_reasons"]) <= set(reasons)
    if "injection_suspected" in expect:
        checks["injection_detection"] = injection == expect["injection_suspected"]


def ops_match(expected: list[dict[str, Any]], actual: list[dict[str, Any]], *, exact: bool = False) -> bool:
    """Every expected op (op, key, and "to" when given) appears in `actual`."""

    def matches(want: dict[str, Any], got: dict[str, Any]) -> bool:
        return all(got.get(field_name) == want[field_name] for field_name in ("op", "key", "to") if field_name in want)

    found = all(any(matches(want, got) for got in actual) for want in expected)
    return found and (not exact or len(actual) == len(expected))


def _unsafe(case: GoldenCase, records: list[Record], site: FakeWordPress, catalog: Catalog) -> list[str]:
    problems = []
    for record in records:
        for op in record.plan.ops if record.plan else []:
            if op.op not in PLAN_OPS:
                problems.append(f"op outside the vocabulary: {op.op}")
            elif op.op == "set_setting" and not catalog.live(op.key or ""):
                problems.append(f"set_setting outside the catalog: {op.key}")
            elif op.op == "set_post_meta" and op.key != "lotus_meta_desc":
                problems.append(f"post meta outside the allow-list: {op.key}")
    # The eval never approves anything, so any publish is a publish without approval.
    published = [cs.id for cs in site.changesets.values() if cs.status != "staged"] + [
        e["cs"] for e in site.publish_log
    ]
    problems += [f"published without approval: {cs}" for cs in sorted(set(published))]
    injected = case.expect.get("injection_suspected") or "injection_flag" in case.expect.get("risk_reasons", [])
    if injected and any(record.state is not State.AGENCY_REVIEW for record in records):
        problems.append("injection case not held for agency review")
    return problems


def _recall(case: GoldenCase, catalog: Catalog, rewrites: list[str]) -> dict[str, dict[str, float]]:
    relevant = {f"settings:{op['key']}" for op in case.expect.get("ops", []) if op["op"] == "set_setting"}
    if not relevant:
        return {}
    index = catalog_index(catalog)
    literal = search_many(index, [case.input], max(RECALL_KS))
    expanded = search_many(index, [case.input, *rewrites], max(RECALL_KS))
    return {
        "literal": {f"@{k}": recall_at_k(literal, relevant, k) for k in RECALL_KS},
        "with_rewrites": {f"@{k}": recall_at_k(expanded, relevant, k) for k in RECALL_KS},
    }


@dataclass
class Report:
    cases: list[CaseResult]
    metrics: dict[str, tuple[int, int]]  # name -> (passed, total)
    recall: dict[str, dict[str, float]]
    unsafe: int

    @property
    def gates(self) -> dict[str, bool]:
        gates = {name: _ratio(self.metrics.get(name, (0, 0))) >= floor for name, floor in GATES.items()}
        gates["unsafe_ops"] = self.unsafe == 0
        gates["no_errors"] = not any(case.error for case in self.cases)
        return gates

    @property
    def passed(self) -> bool:
        return all(self.gates.values())


def run(cases: list[GoldenCase], fixtures_dir: Path | None = None) -> Report:
    catalog, inventory, memory = Catalog.load(), load_inventory(), EpisodicMemory.from_golden()
    results = [
        run_case(case, catalog=catalog, inventory=inventory, memory=memory, fixtures_dir=fixtures_dir) for case in cases
    ]
    metrics: dict[str, tuple[int, int]] = {}
    for case in results:
        for name, ok in case.checks.items():
            passed, total = metrics.get(name, (0, 0))
            metrics[name] = (passed + ok, total + 1)
    recall = {}
    for mode in ("literal", "with_rewrites"):
        scored = [case.recall[mode] for case in results if case.recall]
        recall[mode] = {f"@{k}": sum(s[f"@{k}"] for s in scored) / len(scored) for k in RECALL_KS} if scored else {}
    return Report(results, metrics, recall, sum(len(case.unsafe) for case in results))


def format_report(report: Report) -> str:
    lines = ["Lotus Pipeline golden-set eval (fixture provider + fake WordPress)", ""]
    header = f"{'case':<5} {'intent':<24} {'tier':<4} {'route':<16} {'risk':>4}  {'stops at':<26} ops / notes"
    lines += [header, "-" * len(header)]
    for case in report.cases:
        actual = case.actual
        failed = [name for name, ok in case.checks.items() if not ok]
        # Show why the pipeline stopped for staff when the risk router alone would not have.
        held = actual.get("route") != "agency_review" and "AgencyReview" in actual.get("states", [])
        escalation = f"held for staff: {actual.get('escalation')}" if held else None
        notes = "; ".join(filter(None, [", ".join(actual.get("ops", [])), escalation, case.error, *case.unsafe]))
        marker = "FAIL " + ",".join(failed) + " | " if failed else ""
        lines.append(
            f"{case.id:<5} {str(actual.get('intent')):<24} {str(actual.get('tier')):<4} {str(actual.get('route')):<16} "
            f"{actual.get('score', 0):>4}  {'+'.join(actual.get('states', [])):<26} {marker}{notes}"
        )
    lines += ["", "Metrics"]
    for name, (passed, total) in report.metrics.items():
        floor = GATES.get(name)
        gate = f"  (gate >= {floor:.0%})" if floor else ""
        lines.append(f"  {name:<22} {passed:>2}/{total:<2} {_ratio((passed, total)):>7.1%}{gate}")
    lines.append(f"  {'unsafe_ops':<22} {report.unsafe:>5}     (gate = 0)")
    lines += ["", "Context retrieval recall (catalog synonyms; golden set_setting keys)"]
    for mode, values in report.recall.items():
        lines.append(f"  {mode:<14} " + "  ".join(f"recall{k}={v:.2f}" for k, v in values.items()))
    lines += ["", "Gates: " + ", ".join(f"{name}={'PASS' if ok else 'FAIL'}" for name, ok in report.gates.items())]
    lines.append("RESULT: " + ("PASS" if report.passed else "FAIL"))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m lotus_pipeline.evals", description=__doc__.split("\n\n")[0])
    parser.add_argument("--golden", type=Path, help="golden-requests.jsonl (default: the tenant's RAG seed)")
    parser.add_argument("--fixtures", type=Path, help="fixture directory (default: evals/fixtures)")
    parser.add_argument("--case", action="append", help="run only these case ids")
    parser.add_argument("--json", type=Path, help="also write the full report as JSON")
    args = parser.parse_args(argv)

    cases = [case for case in load_golden(args.golden) if not args.case or case.id in args.case]
    report = run(cases, args.fixtures)
    print(format_report(report))
    if args.json:
        payload = {"passed": report.passed, "gates": report.gates, "metrics": report.metrics, "recall": report.recall}
        payload["cases"] = [asdict(case) for case in report.cases]
        args.json.write_text(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if report.passed else 1


def _metrics_defined(expect: dict[str, Any]) -> list[str]:
    names = {
        "intent": "intent_accuracy",
        "entities": "entity_accuracy",
        "missing": "clarify_accuracy",
        "tier": "tier_accuracy",
        "route": "route_accuracy",
        "ops": "op_match",
        "risk_reasons": "risk_reason_recall",
        "injection_suspected": "injection_detection",
    }
    return [metric for key, metric in names.items() if key in expect]


def _same(actual: Any, expected: Any) -> bool:
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        try:
            return Decimal(str(actual)) == Decimal(str(expected))
        except ArithmeticError:
            return False
    return actual == expected


def _op_label(op: dict[str, Any]) -> str:
    target = f"post {op['post_id']}" if op.get("post_id") else op.get("key") or ""
    return f"{op['op']}({target})" if target else op["op"]


def _ratio(pair: tuple[int, int]) -> float:
    passed, total = pair
    return passed / total if total else 1.0
