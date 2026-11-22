"""Command line: run a founder request end to end, then approve, roll back or audit it.

  python -m lotus_pipeline demo "change the lunch promo price to $12" --case g01
  python -m lotus_pipeline approve <cr_id> --token <approval token>
  python -m lotus_pipeline rollback <cr_id>
  python -m lotus_pipeline audit <cr_id>
  python -m lotus_pipeline tenants list
  python -m lotus_pipeline tenants check <tenant>

Every command works for one tenant from the registry (docs/ai-agency/tenants.json):
--tenant <id>, or $LOTUS_TENANT, or lotus-kitchen. Each tenant keeps its own demo state
under --state-dir/<tenant>/.

--provider fixture replays recorded outputs for a golden case (offline);
--provider anthropic calls the live API (needs LOTUS_MODEL and an API key).
--provider ollama uses a local model through Ollama (needs LOTUS_MODEL, e.g. qwen3:4b).
LOTUS_FAST=1 makes fewer model calls (one intake sample; Tier 0 judged by deterministic checks).
--wp fake runs against an in-process fake site whose state is kept in
--state-dir between commands (delete it to start over); --wp site talks to the
tenant's site from the registry and --wp https://... to another URL (a dev copy).
Real sites need the tenant's secrets: LOTUS_<TENANT>_PIPELINE_SECRET and
LOTUS_<TENANT>_APPROVAL_SECRET (e.g. LOTUS_PHO_SHO_...). When --tenant is not given,
the single-site LOTUS_PIPELINE_SECRET / LOTUS_APPROVAL_SECRET also work.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from . import approval
from .catalog import Catalog
from .config import FixedClock, Secrets, SystemClock
from .evals.runner import golden_now
from .fake_wp import FakeWordPress, connect, load_site, save_site
from .llm import (
    AnthropicProvider,
    FixtureProvider,
    OllamaProvider,
    Provider,
    ProviderError,
    load_fixture,
    roll_dates_forward,
)
from .pipeline import Pipeline, TransitionEvent
from .state import CommandRejected, Record, State, Store
from .tenancy.bundle import TenantBundle
from .tenancy.portin import check_port_in, check_site
from .tenancy.registry import RegistryError, TenantRegistry, TenantUnavailable, UnknownTenant
from .tenancy.vault import EnvVault, FileVault, VaultError
from .theme import price as theme_price
from .trello import InMemoryTrello
from .wp_client import WordPressClient, WordPressError

STATE_DIR_ENV = "LOTUS_STATE_DIR"
TENANT_ENV = "LOTUS_TENANT"
FALLBACK_TENANT = "lotus-kitchen"


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return args.handler(args)
    except (
        CommandRejected,
        approval.ApprovalError,
        WordPressError,
        ProviderError,
        ValueError,
        RegistryError,
        UnknownTenant,
        TenantUnavailable,
        VaultError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="lotus_pipeline", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(required=True)

    def tenant_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--tenant", help=f"tenant id from the registry (default: ${TENANT_ENV} or {FALLBACK_TENANT})")
        p.add_argument("--registry", type=Path, help="tenant registry file (default: docs/ai-agency/tenants.json)")

    def common(p: argparse.ArgumentParser) -> None:
        tenant_args(p)
        p.add_argument("--wp", default="fake", help="'fake', 'site' (the tenant's registered URL) or a site URL")
        p.add_argument("--rest-style", choices=("pretty", "plain"), default="pretty")
        p.add_argument("--state-dir", type=Path, default=_default_state_dir())
        p.add_argument("--brief", action="store_true", help="plain-language progress instead of raw state transitions")

    demo = sub.add_parser("demo", help="run one founder request until it waits for a human")
    demo.add_argument("text")
    demo.add_argument("--provider", choices=("fixture", "anthropic", "ollama"), default="fixture")
    demo.add_argument("--case", help="golden case id whose fixtures to replay (fixture provider)")
    demo.add_argument("--now", help="ISO time with offset, e.g. 2026-11-05T10:00:00+08:00 (fake site only)")
    demo.add_argument("--approve", action="store_true", help="approve the preview immediately")
    common(demo)
    demo.set_defaults(handler=_demo)

    approve = sub.add_parser("approve", help="publish a previewed change with the founder's token")
    approve.add_argument("cr_id")
    approve.add_argument("--token", required=True)
    common(approve)
    approve.set_defaults(handler=_approve)

    rollback = sub.add_parser("rollback", help="undo a live change")
    rollback.add_argument("cr_id")
    common(rollback)
    rollback.set_defaults(handler=_rollback)

    audit = sub.add_parser("audit", help="print the append-only audit trail of a change request")
    audit.add_argument("cr_id")
    common(audit)
    audit.set_defaults(handler=_audit)

    tenants = sub.add_parser("tenants", help="list tenants, or check one against the port-in contract")
    tenants_sub = tenants.add_subparsers(required=True)
    listing = tenants_sub.add_parser("list", help="every tenant in the registry")
    tenant_args(listing)
    listing.set_defaults(handler=_tenants_list)
    check = tenants_sub.add_parser("check", help="registry entry + bundle + secrets (+ live site) for one tenant")
    check.add_argument("tenant_id")
    check.add_argument("--registry", type=Path)
    check.add_argument("--vault", type=Path, help="file vault root (<root>/<tenant>/wp.json); default: environment")
    check.add_argument("--site", action="store_true", help="also make a signed read of the tenant's live site")
    check.set_defaults(handler=_tenants_check)
    return parser


class Session:
    """Wires the pipeline for one CLI invocation and persists demo state afterwards."""

    def __init__(self, args: argparse.Namespace, provider_name: str | None = None, case: str | None = None):
        explicit = args.tenant or os.environ.get(TENANT_ENV)
        tenant_id = explicit or FALLBACK_TENANT
        record = TenantRegistry.load(args.registry).require_active(tenant_id)
        bundle = TenantBundle.load(tenant_id)
        self.tenant = record.tenant
        state_dir = args.state_dir / tenant_id  # tenants never share demo state, secrets or a database
        state_dir.mkdir(parents=True, exist_ok=True)
        self.state_file = state_dir / "demo-state.json"
        saved = json.loads(self.state_file.read_text()) if self.state_file.exists() else {}
        # Later commands (approve, rollback) re-plan with the same provider if the site drifted.
        self.provider_name = provider_name or saved.get("provider", "fixture")
        self.case = case or saved.get("case")
        self.catalog = bundle.catalog
        self.fake: FakeWordPress | None = None
        if args.wp == "fake":
            now = getattr(args, "now", None) or (golden_now(case) if case else None) or saved.get("now")
            self.clock = FixedClock(datetime.fromisoformat(now)) if now else SystemClock()
            self.secrets = Secrets(**saved["secrets"]) if "secrets" in saved else _demo_secrets()
            self.fake = FakeWordPress(
                catalog=self.catalog,
                clock=self.clock,
                pipeline_secret=self.secrets.pipeline,
                approval_secret=self.secrets.approval,
                tenant=self.tenant,
            )
            if "site" in saved:
                load_site(self.fake, saved["site"])
            wp = connect(self.fake, self.secrets.pipeline)
        else:
            if args.wp != "site":
                self.tenant = replace(self.tenant, site_url=args.wp.rstrip("/"))
            self.clock = SystemClock()
            self.secrets = EnvVault(unscoped_tenant=None if explicit else tenant_id).secrets_for(tenant_id)
            wp = WordPressClient(self.tenant.site_url, self.secrets.pipeline, rest_style=args.rest_style)
        self.brief = getattr(args, "brief", False)
        self.board = InMemoryTrello()
        self.pipeline = Pipeline(
            provider=self._provider(),
            wp=wp,
            store=Store(str(state_dir / "pipeline.sqlite3")),
            catalog=self.catalog,
            tenant=self.tenant,
            secrets_=self.secrets,
            inventory=bundle.inventory,
            memory=bundle.memory,
            brand_kit=bundle.brand_kit,
            clock=self.clock,
            projector=self.board,
            on_event=BriefPrinter(self.catalog) if getattr(args, "brief", False) else _print_event,
            fast=os.environ.get("LOTUS_FAST", "").strip() == "1",
        )

    def _provider(self) -> Provider:
        if self.provider_name == "fixture" and not self.case:
            # approve/rollback/audit only call a model to re-plan after drift; without a case that fails loudly.
            return FixtureProvider("(no case)", fixtures={})
        if self.provider_name == "fixture" and self.fake is None:
            # A real site renders with today's date, not the golden case's pinned "now".
            fixture, days = roll_dates_forward(load_fixture(self.case), self.tenant.local_now(self.clock).date())
            if days:
                print(
                    f"note: {self.case} recorded dates moved {days // 7} week(s) forward to stay in the future",
                    file=sys.stderr,
                )
            return FixtureProvider(self.case, fixtures=fixture)
        return _provider(self.provider_name, self.case)

    def save(self) -> None:
        state: dict[str, object] = {"provider": self.provider_name, "case": self.case}
        if self.fake is not None:
            state |= {
                "now": self.clock.now().isoformat() if isinstance(self.clock, FixedClock) else None,
                "secrets": {"pipeline": self.secrets.pipeline, "approval": self.secrets.approval},
                "site": save_site(self.fake),
            }
        self.state_file.write_text(json.dumps(state, ensure_ascii=False, indent=1))
        self.state_file.chmod(0o600)


def _demo(args: argparse.Namespace) -> int:
    session = Session(args, args.provider, args.case)
    if not args.brief:
        print(f'Founder: "{args.text}"')
    records = session.pipeline.submit(args.text, case_id=args.case)
    for record in records:
        _print_outcome(session, record)
        message = next((m for m in session.pipeline.outbox if m.cr_id == record.cr_id and m.approval_token), None)
        if message and args.approve:
            print("\nFounder approves:")
            session.pipeline.approve(record.cr_id, message.approval_token)
        elif message:
            print(f"\nApprove:  python -m lotus_pipeline approve {record.cr_id} --token {message.approval_token}")
    if args.approve:
        print(f"Undo:     python -m lotus_pipeline rollback {records[0].cr_id}")
    session.save()
    return 0


def _approve(args: argparse.Namespace) -> int:
    session = Session(args)
    record = session.pipeline.approve(args.cr_id, args.token)
    session.save()
    _print_state(session, record)
    return 0 if record.state is State.LIVE else 1


def _rollback(args: argparse.Namespace) -> int:
    session = Session(args)
    record = session.pipeline.undo(args.cr_id, actor="founder")
    session.save()
    _print_state(session, record)
    return 0


def _print_state(session: Session, record: Record) -> None:
    if session.brief:
        print(f"Change request {record.cr_id}: {_STATE_WORDS.get(record.state, record.state.value)}")
    else:
        print(f"{record.cr_id} is {record.state.value}")


def _audit(args: argparse.Namespace) -> int:
    session = Session(args)
    tz = session.pipeline.tenant.tz
    for entry in session.pipeline.store.audit(args.cr_id):
        moved = f"{entry.from_state} -> {entry.to_state}" if entry.action == "transition" else entry.action
        when = datetime.fromtimestamp(entry.at, tz).isoformat()
        print(f"{when}  {entry.actor:<16} {moved}  {json.dumps(entry.detail, ensure_ascii=False)[:160]}")
    return 0


def _tenants_list(args: argparse.Namespace) -> int:
    for record in TenantRegistry.load(args.registry).records():
        t = record.tenant
        print(f"{t.tenant_id:<20} {record.status:<7} {t.name:<24} {t.site_url}  ({t.timezone}, {t.currency})")
    return 0


def _tenants_check(args: argparse.Namespace) -> int:
    registry = TenantRegistry.load(args.registry)
    vault = FileVault(args.vault) if args.vault else EnvVault()
    report = check_port_in(args.tenant_id, registry=registry, vault=vault)
    if args.site and report.ok:
        record, pair = registry.get(args.tenant_id), vault.secrets_for(args.tenant_id)
        check_site(WordPressClient(record.tenant.site_url, pair.pipeline), report)
    print("\n".join(report.lines()))
    return 0 if report.ok else 1


def _print_event(event: TransitionEvent) -> None:
    move = event.target.value if event.source is None else f"{event.source.value} -> {event.target.value}"
    summary = ", ".join(f"{k}={_short(v)}" for k, v in event.detail.items() if v not in (None, [], {}))
    print(f"  {move:<34} {event.actor:<16} {summary}")


def _print_outcome(session: Session, record: Record) -> None:
    record = session.pipeline.store.get(record.cr_id)
    if session.brief:
        _print_brief_outcome(session, record)
        return
    print(f"\n{record.cr_id}: {record.state.value}  (Trello list: {session.board.cards.get(record.cr_id)})")
    if record.request:
        print(f"Intake: {record.request.intent} {json.dumps(record.request.entities, ensure_ascii=False)}")
    if record.risk and record.risk.route != "clarify":
        print(f"Risk: {record.risk.score} -> {record.risk.route} (tier {record.risk.tier})")
        for signal in record.risk.signals:
            print(f"  +{signal.points:<4} {signal.code:<30} {signal.detail}")
    if record.escalation:
        print(f"Waiting for agency staff: {record.escalation}")
    for message in (m for m in session.pipeline.outbox if m.cr_id == record.cr_id):
        print("\nMessage to founder:\n  " + message.text.replace("\n", "\n  "))


_ROUTES = {"founder_preview": "founder preview", "agency_review": "agency staff", "clarify": "ask the founder"}


def _print_brief_outcome(session: Session, record: Record) -> None:
    print(f"\nChange request {record.cr_id}: {_STATE_WORDS.get(record.state, record.state.value)}")
    if record.risk and record.risk.route != "clarify":
        route = _ROUTES.get(record.risk.route, record.risk.route)
        print(f"Risk {record.risk.score}/100, goes to {route} (tier {record.risk.tier})")
        for signal in record.risk.signals:
            print(f"  +{signal.points} {signal.detail}")
    if record.escalation:
        print(f"Waiting for agency staff: {record.escalation}")
    for message in (m for m in session.pipeline.outbox if m.cr_id == record.cr_id):
        print("\nMessage to founder:\n  " + message.text.replace("\n", "\n  "))


_STATE_WORDS = {
    State.CLARIFYING: "waiting for the founder's answer",
    State.AGENCY_REVIEW: "waiting for agency staff",
    State.FOUNDER_PREVIEW: "preview ready, waiting for the founder's approval",
    State.LIVE: "live on the site",
    State.ROLLED_BACK: "rolled back",
    State.CANCELLED: "cancelled",
    State.EXPIRED: "expired",
}


class BriefPrinter:
    """Prints each lifecycle step as one plain sentence (for demos), instead of raw transitions."""

    def __init__(self, catalog: Catalog):
        self._catalog = catalog

    def __call__(self, event: TransitionEvent) -> None:
        for line in self.lines(event):
            print(line)

    def lines(self, event: TransitionEvent) -> list[str]:
        d, target, source = event.detail, event.target, event.source
        if target is State.RECEIVED:
            return ["  + request received"]
        if target is State.PLANNED:
            if source is State.RECEIVED:
                values = ", ".join(f"{k} {_num(v)}" for k, v in (d.get("entities") or {}).items() if k != "currency")
                intent = str(d.get("intent", "")).replace("_", " ")
                return [f"  + understood: {intent}" + (f" ({values})" if values else "")]
            if source is State.QA:
                return [f"  ~ the checks asked for a fix, planning again (try {d.get('retry')}): {d.get('hint', '')}"]
            return ["  ~ planning again: " + str(d.get("reason", "the site or the request changed"))]
        if target is State.STAGED:
            return ["  + staged on WordPress (not live yet):"] + [f"      {self._op(op)}" for op in d.get("ops", [])]
        if target is State.QA:
            return ["  . checking the preview"]
        if target is State.FOUNDER_PREVIEW:
            return ["  + checks passed, preview ready for the founder"]
        if target is State.AGENCY_REVIEW:
            return [f"  ! sent to agency staff: {d.get('reason', '')}"]
        if target is State.CLARIFYING:
            return ["  ? the founder needs to answer a question first"]
        if target is State.PUBLISHING:
            return ["  + founder approved, publishing"]
        if target is State.LIVE:
            return ["  + live on the site (smoke test passed)"]
        if target is State.ROLLED_BACK:
            return [f"  ~ rolled back ({d.get('reason', '')})"]
        return [f"  {target.value}"]

    def _op(self, op: dict[str, Any]) -> str:
        if op.get("op") == "set_setting":
            setting = self._catalog.live(op.get("key", ""))
            label = setting.label if setting else op.get("key")
            return f"{label}: {self._value(setting, op.get('from'))} -> {self._value(setting, op.get('to'))}"
        if op.get("op") == "set_post_meta":
            return f"SEO description of post {op.get('post_id')}"
        if op.get("op") == "upsert_post_blocks":
            return f"content of post {op.get('post_id')}"
        return str(op.get("op"))

    @staticmethod
    def _value(setting: Any, value: Any) -> str:
        if value in (None, ""):
            return "(empty)"
        if setting is not None and setting.type == "decimal":
            return theme_price(str(value)) or str(value)
        text = str(value)
        return f'"{text}"' if len(text) <= 40 else f'"{text[:37]}..."'


def _provider(name: str, case: str | None) -> Provider:
    if name == "anthropic":
        return AnthropicProvider()
    if name == "ollama":
        return OllamaProvider()
    if not case:
        raise ValueError("--provider fixture needs --case <golden id> (or use --provider anthropic)")
    return FixtureProvider(case)


def _demo_secrets() -> Secrets:
    print("note: fake site with freshly generated demo secrets", file=sys.stderr)
    return Secrets(pipeline=secrets.token_hex(32), approval=secrets.token_hex(32))


def _default_state_dir() -> Path:
    return Path(os.environ.get(STATE_DIR_ENV) or Path.home() / ".local" / "state" / "lotus-pipeline")


def _short(value: object) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 70 else text[:67] + "..."


def _num(value: Any) -> Any:
    """12.0 -> 12 for display; anything else unchanged."""
    return int(value) if isinstance(value, float) and value.is_integer() else value
