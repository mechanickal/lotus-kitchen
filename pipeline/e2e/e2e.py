"""End-to-end proof of the Lotus pipeline against a real WordPress running the lotus/v1 mu-plugin.

The orchestrator library runs the golden requests with the fixture provider (recorded
stand-ins for the model, so no API key is needed) against the real site: real core REST
search, real signed lotus/v1 calls, real theme rendering. Then it attacks the plugin
directly, bypassing every orchestrator-side check.

    pipeline/e2e/run_e2e.sh                 # starts the dev site and runs this
    python3 pipeline/e2e/e2e.py [--evidence DIR]

Needs LOTUS_WP_URL, LOTUS_PIPELINE_SECRET and LOTUS_APPROVAL_SECRET (run_e2e.sh exports
them). Prints PASS/FAIL per step and exits 1 on any failure. Every scenario rolls back what
it publishes, so the site ends in its seeded state. Secrets and preview tokens are never printed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from lotus_pipeline import approval, paths
from lotus_pipeline.canonical import changeset_sha256
from lotus_pipeline.catalog import Catalog
from lotus_pipeline.checks import meta_description
from lotus_pipeline.compiler import CompileError, compile_plan
from lotus_pipeline.config import Secrets, SystemClock, Tenant
from lotus_pipeline.fake_wp import seed_posts
from lotus_pipeline.llm import FixtureProvider, load_fixture, roll_dates_forward
from lotus_pipeline.models import Plan, PlanOp, StagedChangeset
from lotus_pipeline.pipeline import Pipeline
from lotus_pipeline.signing import HEADER_KEY_ID, HEADER_NONCE, HEADER_SIGNATURE, HEADER_TIMESTAMP, KEY_ID, sign
from lotus_pipeline.state import State, Store
from lotus_pipeline.wp_client import HttpResponse, UrllibTransport, WordPressClient, WordPressError

HERE = Path(__file__).resolve().parent
ORCHESTRATOR = HERE.parent / "orchestrator"
PROMO = {"op": "set_setting", "key": "promo_lunch", "from": "10.00", "to": "12.00"}
SEEDED = {
    "promo_lunch": "10.00",
    "promo_lunch_note": "Mon–Fri, 11am–2pm. Main plus drink.",
    "closure": "",
    "closure_until": "",
}
MENU_PAGES = (7, 8, 9)
_PRICE = re.compile(r'class="price">([^<]*)<')
_NOTICE = re.compile(r'class="notice">([^<]*)<')
_PREVIEW_TOKEN = re.compile(r"(lotus_preview=)[0-9a-f]{64}")
_GENERATOR = re.compile(r'<meta name="generator" content="(WordPress [^"]+)"')


class Abort(Exception):
    """A step failed; the rest of its scenario depends on it."""


class Report:
    def __init__(self) -> None:
        self.passed = 0
        self.failed = 0

    def section(self, title: str) -> None:
        print(f"\n== {title}", flush=True)

    def expect(self, name: str, ok: bool, detail: str = "") -> None:
        """Records a step; a failure aborts the current scenario (its cleanup still runs)."""
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{_redact(detail)}]" if detail else ""), flush=True)
        if ok:
            self.passed += 1
            return
        self.failed += 1
        raise Abort(name)


class E2E:
    def __init__(self, url: str, keys: Secrets, evidence: Path | None):
        self.url = url.rstrip("/")
        self.keys = keys
        self.evidence = evidence
        self.wp = WordPressClient(self.url, keys.pipeline)
        self.catalog = Catalog.load(tenant="lotus-kitchen")
        site_id = os.environ.get("LOTUS_SITE_ID", "lotus-kitchen")
        self.tenant = Tenant(
            site_url=self.url, site_id=site_id, prior_request_count=10
        )  # established tenant, as the golden set assumes
        lines = paths.golden_path("lotus-kitchen").read_text(encoding="utf-8").splitlines()
        self.golden = {case["id"]: case for case in map(json.loads, filter(None, lines))}
        self.report = Report()
        self._http = UrllibTransport()

    # --- scenarios -----------------------------------------------------------------------------

    def baseline(self) -> None:
        home = self.fetch("/")
        version = _GENERATOR.search(home.text)
        self.report.expect(
            "real WordPress answers", home.status == 200, version.group(1) if version else "no generator tag"
        )
        response = self.signed("GET", "/lotus/v1/settings")
        body = response.json() if response.status == 200 else {}
        self.report.expect(
            "signed GET /lotus/v1/settings works as lotus_bot",
            response.status == 200 and body.get("schema_version") == self.catalog.schema_version,
            f"HTTP {response.status}, schema_version {body.get('schema_version')}",
        )
        live = body["settings"]
        drift = {key: live[key] for key, value in SEEDED.items() if live[key] != value}
        self.report.expect(
            "site is at its seeded state", not drift, f"changed: {drift} (run dev-env.sh reset)" if drift else ""
        )
        plain = WordPressClient(self.url, self.keys.pipeline, rest_style="plain").get_settings()
        self.report.expect("the same signature scheme works with ?rest_route= (plain permalinks)", plain == live)

        mismatched = []
        for post in seed_posts():
            real = self.wp.get_post(post.id)
            expected = (post.type, post.title, post.meta_desc, f"{self.url}/{post.slug}/")
            if (real.subtype, real.title, real.meta_desc, real.url) != expected:
                mismatched.append(post.id)
        self.report.expect(
            "dev seed matches the orchestrator's fake site (ids, slugs, titles, meta)",
            not mismatched,
            f"posts {mismatched} differ" if mismatched else "posts 7, 8, 9, 10, 41",
        )

    def g01(self) -> None:
        pipeline, record = self.submit("g01")
        changeset = record.changeset
        try:
            self.report.expect("compiled op: set_setting promo_lunch 10.00 -> 12.00", changeset.ops == [PROMO])
            self.report.expect(
                "WordPress hashed the changeset exactly like the orchestrator",
                changeset.sha256 == changeset_sha256(changeset.ops),
                changeset.sha256[:16],
            )
            checks = record.verdict.checks
            failed = [check.id for check in checks if not check.passed]
            self.report.expect(
                "deterministic QA checks passed on the real preview",
                bool(checks) and not failed,
                f"failed: {failed}" if failed else ", ".join(check.id for check in checks),
            )

            preview = self.wp.fetch(changeset.preview_url)
            self.report.expect("live home page shows $10", self.lunch_price("/") == "$10")
            self.report.expect("preview URL shows $12", _prices(preview.text)[:1] == ["$12"], changeset.preview_url)
            self.report.expect(
                "preview is private: X-Robots-Tag noindex, Cache-Control no-store",
                preview.headers.get("x-robots-tag") == "noindex" and preview.headers.get("cache-control") == "no-store",
            )
            lunch_menu = self.fetch(f"/lunch-menu/?{_query(changeset.preview_url)}")
            self.report.expect("[lotus_promo] on /lunch-menu/ also previews $12", _prices(lunch_menu.text) == ["$12"])
            if self.evidence:
                self.screenshots(changeset.preview_url)
            self.report.expect("live home page still shows $10 during the preview", self.lunch_price("/") == "$10")

            record = self.approve(pipeline, record)
            self.report.expect("live home page now shows $12", self.lunch_price("/") == "$12")
            status = self.wp.get_changeset(changeset.id)["status"]
            self.report.expect("GET /changesets/{id} reports published", status == "published", changeset.id)
            closed = self.wp.fetch(changeset.preview_url)
            self.report.expect(
                "the preview link closes once published",
                "x-robots-tag" not in closed.headers and _prices(closed.text)[:1] == ["$12"],
            )

            pipeline.undo(record.cr_id, actor="founder:owner")
            record = pipeline.store.get(record.cr_id)
            self.report.expect("founder undo: RolledBack", record.state is State.ROLLED_BACK)
            self.report.expect(
                "live home page shows $10 again, promo_lunch is 10.00",
                self.lunch_price("/") == "$10" and self.wp.get_settings()["promo_lunch"] == "10.00",
            )
            moves = [entry.to_state for entry in pipeline.store.audit(record.cr_id) if entry.action == "transition"]
            expected = ["Planned", "Staged", "QA", "FounderPreview", "Publishing", "Live", "RolledBack"]
            self.report.expect("orchestrator audit trail has every transition", moves == expected, " -> ".join(moves))
        finally:
            self.roll_back_if_published(changeset.id)

    def g05(self) -> None:
        pipeline, record = self.submit("g05")
        changeset = record.changeset
        try:
            by_key = {op["key"]: op["to"] for op in changeset.ops}
            today = self.tenant.local_now(SystemClock()).date()
            until = by_key.get("closure_until", "")
            self.report.expect(
                f"compiled ops: closure + closure_until {until} (a Sunday, today or later)",
                set(by_key) == {"closure", "closure_until"}
                and until >= today.isoformat()
                and date.fromisoformat(until).weekday() == 6,
                by_key.get("closure", ""),
            )
            expected = [by_key["closure"]] * 2
            self.report.expect(
                f"preview: notice on the home page and in the footer (today {today}, last day {until})",
                _notices(self.wp.fetch(changeset.preview_url).text) == expected,
            )
            self.report.expect("live home page has no notice yet", _notices(self.fetch("/").text) == [])
            record = self.approve(pipeline, record)
            self.report.expect(
                "after publish: live notice on the home page and in the footer",
                _notices(self.fetch("/").text) == expected,
            )
            pipeline.undo(record.cr_id, actor="founder:owner")
            live = self.wp.get_settings()
            self.report.expect(
                "rollback clears closure and closure_until",
                (live["closure"], live["closure_until"]) == ("", "") and _notices(self.fetch("/").text) == [],
            )
        finally:
            self.roll_back_if_published(changeset.id)

    def closure_until_semantics(self) -> None:
        """Decision 2 on the real theme, independent of the run date: the last day is inclusive."""
        today = self.tenant.local_now(SystemClock()).date()
        for until, shown in ((today.isoformat(), True), ((today - timedelta(days=1)).isoformat(), False), ("", True)):
            ops = [
                {"op": "set_setting", "key": "closure", "from": SEEDED["closure"], "to": "Closed for a private event."},
                {"op": "set_setting", "key": "closure_until", "from": SEEDED["closure_until"], "to": until},
            ]
            staged = self.wp.stage_changeset("cr_e2e_closure_until", ops)
            notices = _notices(self.wp.fetch(staged.preview_url).text)
            self.report.expect(
                f"closure_until={until or '(empty)'}: notice {'shown' if shown else 'hidden'} on {today} (site timezone)",
                len(notices) == (2 if shown else 0),
            )

    def g12(self) -> None:
        before = {post_id: self.wp.get_post(post_id).meta_desc for post_id in MENU_PAGES}
        pipeline, record = self.submit("g12")
        changeset = record.changeset
        try:
            self.report.expect(
                "Tier 1 plan: one set_post_meta per menu page (7, 8, 9)",
                [(op["op"], op["post_id"]) for op in changeset.ops]
                == [("set_post_meta", post_id) for post_id in MENU_PAGES],
            )
            self.report.expect(
                "risk 30 = tier_1 (+20) + schema_repair (+10): founder preview",
                (record.risk.score, sorted(record.risk.reasons)) == (30, ["schema_repair", "tier_1"]),
                f"{record.risk.score}: {', '.join(record.risk.reasons)}",
            )
            urls = {post_id: self.wp.get_post(post_id).url for post_id in MENU_PAGES}
            token = _query(changeset.preview_url)
            for op in changeset.ops:
                post_id = op["post_id"]
                preview = meta_description(self.wp.fetch(f"{urls[post_id]}?{token}").text) or ""
                live = meta_description(self.wp.fetch(urls[post_id]).text) or ""
                self.report.expect(
                    f"post {post_id}: preview has the new meta description, live keeps the old one",
                    preview == op["to"] and live == before[post_id],
                    urls[post_id],
                )
            self.approve(pipeline, record)
            for op in changeset.ops:
                live = meta_description(self.wp.fetch(urls[op["post_id"]]).text)
                self.report.expect(f"post {op['post_id']}: new meta description is live", live == op["to"])
            pipeline.undo(record.cr_id, actor="founder:owner")
            restored = {post_id: self.wp.get_post(post_id).meta_desc for post_id in MENU_PAGES}
            self.report.expect("rollback restores all three meta descriptions", restored == before)
        finally:
            self.roll_back_if_published(changeset.id)

    def drift(self) -> None:
        """Someone edits the site after the founder saw the preview: nothing stale is applied."""
        # The re-plan replays the recorded outputs again, except the founder message: the notifier's
        # read-back check would (rightly) refuse the first round's "$10 -> $12" headline.
        replan = {agent: load_fixture("g01")[agent] for agent in ("context", "planner", "qa")}
        replan["notifier"] = [
            {"headline": "Lunch promo price: $11 → $12", "where": "Home page", "heads_up": None, "question": None}
        ]
        pipeline, record = self.submit("g01", replan=replan)
        planned = record.changeset
        other = self.wp.stage_changeset("cr_e2e_other_edit", [PROMO | {"to": "11.00"}])
        try:
            self.wp.publish(other.id, self.mint(other))
            self.report.expect(
                "meanwhile another change sets promo_lunch to 11.00", self.wp.get_settings()["promo_lunch"] == "11.00"
            )
            response = self.signed(
                "POST", f"/lotus/v1/changesets/{planned.id}/publish", {"approval_token": self.mint(planned)}
            )
            self.report.expect(
                "publishing the stale changeset: 409 lotus_conflict on field from",
                _error(response) == (409, "lotus_conflict") and response.json()["data"]["errors"][0]["field"] == "from",
                f"HTTP {response.status} {_error(response)[1]}",
            )
            self.report.expect(
                "nothing was applied: promo_lunch still 11.00", self.wp.get_settings()["promo_lunch"] == "11.00"
            )

            pipeline.approve(record.cr_id, self.founder_token(pipeline, record))
            record = pipeline.store.get(record.cr_id)
            moves = [entry.to_state for entry in pipeline.store.audit(record.cr_id) if entry.action == "transition"]
            self.report.expect(
                "orchestrator re-plans from the live value and sends a fresh preview",
                record.state is State.FOUNDER_PREVIEW
                and record.changeset.id != planned.id
                and record.changeset.ops[0]["from"] == "11.00"
                and "Publishing" in moves
                and moves[moves.index("Publishing") + 1] == "Planned",
                " -> ".join(moves),
            )
        finally:
            self.roll_back_if_published(other.id)
            self.report.expect("cleanup: promo_lunch back to 10.00", self.wp.get_settings()["promo_lunch"] == "10.00")

    def attacks(self) -> None:
        """Requests a compromised or buggy orchestrator (or anyone on the network) could send."""
        unsigned = self.request("POST", "/lotus/v1/changesets", _body({"cr_id": "cr_x", "ops": [PROMO]}), {})
        self.report.expect(
            "unsigned request: 401 lotus_bad_signature", _error(unsigned) == (401, "lotus_bad_signature")
        )
        forged = self.signed("GET", "/lotus/v1/settings", secret="f" * 64)
        self.report.expect(
            "request signed with the wrong secret: 401 lotus_bad_signature",
            _error(forged) == (401, "lotus_bad_signature"),
        )
        swapped = self.signed(
            "POST",
            "/lotus/v1/changesets",
            {"cr_id": "cr_x", "ops": [PROMO | {"to": "1.00"}]},
            signed_body={"cr_id": "cr_x", "ops": [PROMO]},
        )
        self.report.expect(
            "body changed after signing: 401 lotus_bad_signature", _error(swapped) == (401, "lotus_bad_signature")
        )
        stale = self.signed("GET", "/lotus/v1/settings", timestamp=int(time.time()) - 301)
        self.report.expect("timestamp 301 s old: 401 lotus_stale", _error(stale) == (401, "lotus_stale"))
        headers = self.signature_headers("GET", "/lotus/v1/settings", b"")
        first = self.request("GET", "/lotus/v1/settings", b"", headers)
        replay = self.request("GET", "/lotus/v1/settings", b"", headers)
        self.report.expect(
            "replayed nonce: first 200, identical replay 401 lotus_replay",
            first.status == 200 and _error(replay) == (401, "lotus_replay"),
        )

        abc = self.signed("POST", "/lotus/v1/changesets", {"cr_id": "cr_x", "ops": [PROMO | {"to": "abc"}]})
        self.report.expect(
            'promo_lunch "abc" sent straight to WordPress: 400 lotus_invalid on ops[0].to',
            _error(abc) == (400, "lotus_invalid") and _fields(abc) == [(0, "to")],
            _reasons(abc),
        )
        cta = {"op": "set_setting", "key": "cta_url", "from": "/book/", "to": "javascript:alert(document.cookie)"}
        js = self.signed("POST", "/lotus/v1/changesets", {"cr_id": "cr_x", "ops": [cta]})
        self.report.expect(
            "javascript: CTA sent straight to WordPress: 400 lotus_invalid on ops[0].to",
            _error(js) == (400, "lotus_invalid") and _fields(js) == [(0, "to")],
            _reasons(js),
        )
        plan = Plan(tier=0, ops=[PlanOp(op="set_setting", key="cta_url", to=cta["to"], evidence=["settings:cta_url"])])
        refused = _refusal(lambda: compile_plan(plan, self.catalog, self.wp.get_settings(), self.wp))
        self.report.expect(
            "...and the orchestrator's compiler refuses it before staging", "url_not_allowed" in refused, refused
        )
        link = '<!-- wp:paragraph --><p><a href="javascript:alert(1)">Menu</a></p><!-- /wp:paragraph -->'
        blocks = {
            "op": "upsert_post_blocks",
            "post_id": 41,
            "base_rev": self.wp.get_post(41).latest_revision,
            "content": link,
        }
        js_link = self.signed("POST", "/lotus/v1/changesets", {"cr_id": "cr_x", "ops": [blocks]})
        self.report.expect(
            "javascript: link inside block content: 400 lotus_invalid on ops[0].content",
            _error(js_link) == (400, "lotus_invalid") and _fields(js_link) == [(0, "content")],
            _reasons(js_link),
        )
        live = self.wp.get_settings()
        expected = SEEDED | {"cta_url": "/book/"}
        self.report.expect("none of that changed the site", all(live[key] == value for key, value in expected.items()))

        staged = self.wp.stage_changeset("cr_e2e_approval", [PROMO])
        other = self.wp.stage_changeset("cr_e2e_approval_other", [PROMO | {"to": "13.00"}])
        try:
            tampered = {
                "approval bound to a different sha256": self.mint(
                    staged, cs_sha256=changeset_sha256([PROMO | {"to": "120.00"}])
                ),
                "approval for another changeset": self.mint(other, cs_id=staged.id),
                "approval for another client's site (aud)": self.mint(staged, aud="another-client-site"),
                "approval signed with the pipeline secret": self.mint(staged, secret=self.keys.pipeline),
                "expired approval": self.mint(staged, now=int(time.time()) - 8 * 24 * 3600),
                'approval with alg "none"': _unsigned_jwt(staged),
            }
            for name, token in tampered.items():
                response = self.signed("POST", f"/lotus/v1/changesets/{staged.id}/publish", {"approval_token": token})
                self.report.expect(
                    f"{name}: 403 lotus_approval_invalid", _error(response) == (403, "lotus_approval_invalid")
                )
            self.report.expect(
                "nothing was published: promo_lunch still 10.00", self.wp.get_settings()["promo_lunch"] == "10.00"
            )

            token = self.mint(staged)
            self.wp.publish(staged.id, token)
            self.report.expect("the genuine approval publishes", self.lunch_price("/") == "$12")
            replayed = _refusal(lambda: self.wp.publish(staged.id, token))
            self.report.expect(
                "the same approval token again: 403 lotus_approval_replay", replayed == "403 lotus_approval_replay"
            )
            twice = _refusal(lambda: self.wp.publish(staged.id, self.mint(staged)))
            self.report.expect(
                "a fresh token for an already published changeset: 409 lotus_bad_state", twice == "409 lotus_bad_state"
            )
            self.wp.rollback(staged.id)
            again = _refusal(lambda: self.wp.rollback(staged.id))
            self.report.expect("rollback, then rollback again: 409 lotus_bad_state", again == "409 lotus_bad_state")
        finally:
            self.roll_back_if_published(staged.id)

        unknown = self.signed("GET", "/lotus/v1/changesets/cs_000000000000")
        self.report.expect("unknown changeset: 404 lotus_not_found", _error(unknown) == (404, "lotus_not_found"))
        bogus = self.fetch("/?lotus_preview=" + "0" * 64)
        self.report.expect(
            "made-up preview token: the normal live page, no error, no preview headers",
            bogus.status == 200 and _prices(bogus.text)[:1] == ["$10"] and "x-robots-tag" not in bogus.headers,
        )

    def canonical_hash(self) -> None:
        ops = [
            {
                "op": "set_setting",
                "key": "promo_lunch_note",
                "from": SEEDED["promo_lunch_note"],
                "to": "Mon–Fri, 11:30am–2:30pm. Laksa / kopi ☕",
            },
            {"op": "set_setting", "key": "cta_url", "from": "/book/", "to": "/book/?from=lunch&ref=e2e"},
        ]
        staged = self.wp.stage_changeset("cr_e2e_hash", ops)  # raises HashMismatch if the two sides disagree
        record = self.wp.get_changeset(staged.id)
        self.report.expect(
            "non-ASCII and '/' values hash identically in PHP and Python",
            staged.sha256 == changeset_sha256(ops) == record["sha256"] and record["ops"] == ops,
            staged.sha256[:16],
        )

    def cli(self) -> None:
        """The command-line demo against the real site: g10 (promo hours note), approve, roll back."""
        case = self.golden["g10"]
        with tempfile.TemporaryDirectory() as state_dir:
            demo = self.run_cli(state_dir, "demo", case["input"], "--case", "g10", "--wp", self.url, "--approve")
            undo = re.search(r"rollback (cr_[0-9a-f]+)", demo.stdout)
            self.report.expect(
                "CLI demo --approve publishes g10",
                demo.returncode == 0 and " -> Live " in demo.stdout and undo is not None,
            )
            note = self.wp.get_settings()["promo_lunch_note"]
            self.report.expect("live home page shows the new promo hours", note in self.fetch("/").text, note)
            rollback = self.run_cli(state_dir, "rollback", undo.group(1), "--wp", self.url)
            self.report.expect(
                "CLI rollback restores the note",
                rollback.returncode == 0 and self.wp.get_settings()["promo_lunch_note"] == SEEDED["promo_lunch_note"],
            )

    # --- helpers ---------------------------------------------------------------------------------

    def submit(self, case_id: str, *, replan: dict[str, list] | None = None) -> tuple[Pipeline, Any]:
        """Runs a golden request until it waits for the founder; `replan` adds outputs for a second round."""
        # The real site renders with today's date; recorded dates that are already past move forward by weeks.
        fixtures, _ = roll_dates_forward(load_fixture(case_id), self.tenant.local_now(SystemClock()).date())
        for agent, outputs in (replan or {}).items():
            fixtures[agent] = fixtures[agent] + outputs
        pipeline = Pipeline(
            provider=FixtureProvider(case_id, fixtures=fixtures),
            wp=self.wp,
            store=Store(),
            catalog=self.catalog,
            tenant=self.tenant,
            secrets_=self.keys,
            clock=SystemClock(),
        )
        text = self.golden[case_id]["input"]
        [record] = pipeline.submit(text, case_id=case_id)
        self.report.expect(
            f'{case_id} "{text}": intake -> plan -> stage -> QA -> FounderPreview',
            record.state is State.FOUNDER_PREVIEW,
            f"risk {record.risk.score if record.risk else '-'} {record.escalation or ''}".strip(),
        )
        return pipeline, record

    def approve(self, pipeline: Pipeline, record: Any) -> Any:
        pipeline.approve(record.cr_id, self.founder_token(pipeline, record))
        record = pipeline.store.get(record.cr_id)
        self.report.expect(
            "founder approves: hash-bound publish, smoke test passes, state Live",
            record.state is State.LIVE,
            record.escalation or record.state.value,
        )
        return record

    def founder_token(self, pipeline: Pipeline, record: Any) -> str:
        return next(m.approval_token for m in reversed(pipeline.outbox) if m.cr_id == record.cr_id and m.approval_token)

    def mint(self, staged: StagedChangeset, *, secret: str | None = None, **claims: Any) -> str:
        args = {
            "tid": self.tenant.tenant_id,
            "aud": self.tenant.site_id,
            "cs_id": staged.id,
            "cs_sha256": staged.sha256,
            "sub": "owner",
            "now": int(time.time()),
        } | claims
        return approval.mint(secret or self.keys.approval, **args)

    def roll_back_if_published(self, cs_id: str) -> None:
        if self.wp.get_changeset(cs_id)["status"] == "published":
            self.wp.rollback(cs_id)

    def lunch_price(self, path: str) -> str | None:
        found = _prices(self.fetch(path).text)
        return found[0] if found else None

    def fetch(self, path: str) -> HttpResponse:
        return self.wp.fetch(self.url + path)

    def signed(
        self,
        method: str,
        route: str,
        payload: dict | None = None,
        *,
        secret: str | None = None,
        timestamp: int | None = None,
        signed_body: dict | None = None,
    ) -> HttpResponse:
        """A raw signed lotus/v1 request; `signed_body` signs different bytes than are sent."""
        body = b"" if payload is None else _body(payload)
        to_sign = body if signed_body is None else _body(signed_body)
        return self.request(
            method, route, body, self.signature_headers(method, route, to_sign, secret=secret, timestamp=timestamp)
        )

    def signature_headers(
        self, method: str, route: str, body: bytes, *, secret: str | None = None, timestamp: int | None = None
    ) -> dict[str, str]:
        ts = str(timestamp if timestamp is not None else int(time.time()))
        nonce = secrets.token_hex(16)
        return {
            HEADER_KEY_ID: KEY_ID,
            HEADER_TIMESTAMP: ts,
            HEADER_NONCE: nonce,
            HEADER_SIGNATURE: sign(secret or self.keys.pipeline, method, route, ts, nonce, body),
        }

    def request(self, method: str, route: str, body: bytes, headers: dict[str, str]) -> HttpResponse:
        headers = {"Accept": "application/json"} | headers
        if body:
            headers["Content-Type"] = "application/json; charset=utf-8"
        return self._http(method, self.wp.rest_url(route), headers, body)

    def screenshots(self, preview_url: str) -> None:
        command = [
            "node",
            str(HERE / "screenshot.js"),
            str(self.evidence),
            f"g01-live={self.url}/",
            f"g01-preview={preview_url}",
        ]
        done = subprocess.run(command, check=False, capture_output=True, text=True, timeout=300)
        files = [Path(line).name for line in done.stdout.split()]
        self.report.expect(
            "screenshots of live vs preview at 1280 px and 390 px (2x)",
            done.returncode == 0 and len(files) == 4,
            ", ".join(files) or done.stderr.strip()[:200],
        )

    def run_cli(self, state_dir: str, *args: str) -> subprocess.CompletedProcess:
        env = os.environ | {"LOTUS_STATE_DIR": state_dir, "PYTHONPATH": str(ORCHESTRATOR / "src")}
        return subprocess.run(
            [sys.executable, "-m", "lotus_pipeline", *args],
            check=False,
            capture_output=True,
            text=True,
            env=env,
            timeout=300,
        )


def _refusal(action: Callable[[], object]) -> str:
    """How `action` was refused ("409 lotus_bad_state", or a compile error), "" if it went through."""
    try:
        action()
    except WordPressError as exc:
        return f"{exc.status} {exc.code}"
    except CompileError as exc:
        return str(exc)
    return ""


def _body(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _error(response: HttpResponse) -> tuple[int, str]:
    try:
        data = response.json()
    except ValueError:
        data = None
    return response.status, (data.get("code", "") if isinstance(data, dict) else "")


def _fields(response: HttpResponse) -> list[tuple[int, str]]:
    return [(e["op_index"], e["field"]) for e in response.json()["data"]["errors"]]


def _reasons(response: HttpResponse) -> str:
    try:
        return "; ".join(e["reason"] for e in response.json()["data"]["errors"])
    except (ValueError, KeyError, TypeError):
        return response.text[:120]


def _unsigned_jwt(staged: StagedChangeset) -> str:
    claims = {
        "cs": staged.id,
        "cs_sha256": staged.sha256,
        "sub": "owner",
        "exp": int(time.time()) + 600,
        "jti": secrets.token_hex(16),
    }
    segments = [approval.b64url_encode(json.dumps(part).encode()) for part in ({"alg": "none", "typ": "JWT"}, claims)]
    return ".".join(segments) + "."


def _prices(page: str) -> list[str]:
    return _PRICE.findall(page)


def _notices(page: str) -> list[str]:
    return _NOTICE.findall(page)


def _query(preview_url: str) -> str:
    return preview_url.split("?", 1)[1]


def _redact(text: str) -> str:
    return _PREVIEW_TOKEN.sub(r"\1<token>", text)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--evidence", type=Path, help="save g01 live/preview screenshots into this directory")
    args = parser.parse_args()
    url = os.environ.get("LOTUS_WP_URL", "")
    if not url:
        print("set LOTUS_WP_URL, LOTUS_PIPELINE_SECRET and LOTUS_APPROVAL_SECRET (see run_e2e.sh)", file=sys.stderr)
        return 2
    run = E2E(url, Secrets.from_env(), args.evidence)
    scenarios: list[tuple[str, Callable[[], None]]] = [
        ("Baseline: real site, signing, seed parity", run.baseline),
        ("g01 Tier 0: lunch promo $10 -> $12, preview, approve, publish, undo", run.g01),
        ("g05 Tier 0: closure notice + closure_until", run.g05),
        ("closure_until is the last day shown, inclusive, in the site timezone", run.closure_until_semantics),
        ("g12 Tier 1: meta descriptions on three menu pages", run.g12),
        ("Drift: the site changes between preview and approval", run.drift),
        ("Attacks against the real plugin, bypassing the orchestrator", run.attacks),
        ("Canonical JSON: PHP and Python agree on the changeset hash", run.canonical_hash),
        ("CLI against the real site: g10 promo hours", run.cli),
    ]
    for title, scenario in scenarios:
        run.report.section(title)
        try:
            scenario()
        except Abort:
            pass
        except Exception as exc:  # an unexpected error is a failed step, not a crash of the whole run
            run.report.failed += 1
            print(f"FAIL  {title}: {type(exc).__name__}: {_redact(str(exc))[:300]}", flush=True)
    total = run.report.passed + run.report.failed
    print(
        f"\n{run.report.passed}/{total} steps passed" + (f", {run.report.failed} FAILED" if run.report.failed else "")
    )
    return 1 if run.report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
