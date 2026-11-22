"""Many clients, one pipeline: registry, vault, bundles, isolation, queue fairness, gateway, port-in.

The cross-tenant tests play a client (or a bug) trying to read, change or approve another client's
work, and check that the data layer, the tokens and the sites refuse it, not a prompt.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import sqlite3
import threading
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from lotus_pipeline import approval
from lotus_pipeline.config import FixedClock, Secrets
from lotus_pipeline.fake_wp import FakeWordPress, connect
from lotus_pipeline.llm import Completion, FixtureProvider, load_fixture
from lotus_pipeline.paths import check_tenant_id, rag_dir
from lotus_pipeline.state import CommandRejected, CrossTenantAccess, Record, State, Store
from lotus_pipeline.tenancy import (
    CircuitBreaker,
    EnvVault,
    FileVault,
    Gateway,
    GatewayRefused,
    JobQueue,
    LimitedProvider,
    MemoryVault,
    ModelGate,
    PipelineFactory,
    RateLimiter,
    TenantBundle,
    TenantRegistry,
    TenantUnavailable,
    UnknownTenant,
    VaultError,
    Worker,
    check_port_in,
    run_pool,
)
from lotus_pipeline.tenancy.registry import RegistryError, paused, record_to_dict
from lotus_pipeline.tenancy.vault import check_unshared
from lotus_pipeline.trello import InMemoryTrello

from .conftest import NOW

LOTUS, PHO = "lotus-kitchen", "pho-sho"
G01 = "change the lunch promo price to $12"
PAIRS = {
    LOTUS: Secrets(pipeline="lotus-pipeline-secret-0123456789abcdef", approval="lotus-approval-secret-0123456789abcd"),
    PHO: Secrets(pipeline="pho-pipeline-secret-0123456789abcdefgh", approval="pho-approval-secret-0123456789abcdefgh"),
}
LOTUS_PHONE, PHO_PHONE = "+65 9000 0001", "+61 400 000 002"


@pytest.fixture
def registry() -> TenantRegistry:
    return TenantRegistry.load()


@pytest.fixture
def world(registry):
    """Two tenants on one shared store, each with its own fake site, secrets and fixture-driven model."""
    clock = FixedClock(NOW)
    store = Store()
    vault = MemoryVault(PAIRS)
    sites = {
        tid: FakeWordPress(
            catalog=TenantBundle.load(tid).catalog,
            clock=clock,
            pipeline_secret=PAIRS[tid].pipeline,
            approval_secret=PAIRS[tid].approval,
            tenant=registry.get(tid).tenant,
        )
        for tid in (LOTUS, PHO)
    }
    factory = PipelineFactory(
        registry=registry,
        vault=vault,
        store=store,
        clock=clock,
        provider_for=lambda record: FixtureProvider("g01", fixtures=copy.deepcopy(load_fixture("g01"))),
        wordpress_for=lambda record, pair: connect(sites[record.tenant_id], pair.pipeline),
        sleep=lambda _s: None,
        projector=(board := InMemoryTrello()),
    )
    queue = JobQueue()
    outbox = []
    return SimpleNamespace(
        clock=clock,
        board=board,
        store=store,
        vault=vault,
        sites=sites,
        factory=factory,
        queue=queue,
        worker=Worker(queue, factory, deliver=outbox.append),
        gateway=Gateway(registry, queue, store),
        outbox=outbox,
    )


def _token(outbox, cr_id):
    return next(m.approval_token for m in reversed(outbox) if m.cr_id == cr_id and m.approval_token)


# --- registry ------------------------------------------------------------------------------------------


def test_repository_registry_lists_two_isolated_tenants(registry):
    assert registry.ids() == [LOTUS, PHO]
    lotus, pho = registry.get(LOTUS).tenant, registry.get(PHO).tenant
    assert (lotus.site_id, pho.site_id) == (LOTUS, PHO)
    assert (pho.timezone, pho.currency) == ("Australia/Melbourne", "AUD")
    assert lotus.gateway_url.endswith("/t/lotus-kitchen") and pho.gateway_url.endswith("/t/pho-sho")
    assert set(lotus.staff_member_ids).isdisjoint(pho.staff_member_ids)


def test_sender_maps_to_exactly_one_tenant_whatever_the_formatting(registry):
    record, sender = registry.tenant_for_sender("whatsapp", "+6590000001")
    assert record.tenant_id == LOTUS and sender.person == "owner"
    assert registry.tenant_for_sender("whatsapp", "+61-400-000-002")[0].tenant_id == PHO
    assert registry.tenant_for_sender("dashboard", "OWNER@lotus.test")[0].tenant_id == LOTUS
    with pytest.raises(UnknownTenant):
        registry.tenant_for_sender("whatsapp", "+1 555 0100")
    with pytest.raises(UnknownTenant):
        registry.tenant_for_sender("sms", "+6590000001")  # a channel is part of the identity


def _entries(registry):
    return copy.deepcopy(registry.to_dict())


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda e: e["tenants"][1]["site"].update(site_id=LOTUS), "site id"),
        (lambda e: e["tenants"][1]["site"].update(url="https://lotus.test/"), "site URL"),
        (
            lambda e: e["tenants"][1]["senders"].append(
                {"channel": "whatsapp", "id": "+6590000001", "person": "owner"}
            ),
            "sender",
        ),
        (lambda e: e["tenants"][1].update(tenant_id=LOTUS), "listed twice"),
        (lambda e: e["tenants"][1].update(tenant_id="../lotus"), "slug"),
        (lambda e: e["tenants"][1]["site"].update(url="http://pho-sho.test"), "https"),
        (lambda e: e["tenants"][1].update(approver="nobody"), "approver"),
        (lambda e: e["tenants"][1].update(timezone="Mars/Olympus"), "timezone"),
        (lambda e: e["tenants"][1].update(status="deleted"), "status"),
        (lambda e: e.update(schema_version="0"), "schema_version"),
    ],
)
def test_registry_refuses_entries_that_would_blur_tenants(registry, mutate, message):
    raw = _entries(registry)
    mutate(raw)
    with pytest.raises(RegistryError, match=message):
        TenantRegistry.from_dict(raw)


def test_registry_round_trips(registry):
    again = TenantRegistry.from_dict(json.loads(json.dumps(registry.to_dict())))
    assert [record_to_dict(r) for r in again.records()] == [record_to_dict(r) for r in registry.records()]


def test_local_dev_sites_may_use_plain_http(registry):
    raw = _entries(registry)
    raw["tenants"][1]["site"]["url"] = "http://127.0.0.1:8891"
    assert TenantRegistry.from_dict(raw).get(PHO).tenant.site_url == "http://127.0.0.1:8891"


def test_tenant_ids_are_slugs():
    assert check_tenant_id("pho-sho") == "pho-sho"
    for bad in ("", "Pho", "../x", "a/b", "-x", "x-", "a" * 64):
        with pytest.raises(ValueError):
            check_tenant_id(bad)
    with pytest.raises(ValueError):
        rag_dir("../lotus-kitchen")


# --- vault ---------------------------------------------------------------------------------------------


def test_env_vault_uses_per_tenant_names_and_never_borrows_another_tenants(monkeypatch):
    env = {
        "LOTUS_PHO_SHO_PIPELINE_SECRET": PAIRS[PHO].pipeline,
        "LOTUS_PHO_SHO_APPROVAL_SECRET": PAIRS[PHO].approval,
        "LOTUS_PIPELINE_SECRET": PAIRS[LOTUS].pipeline,
        "LOTUS_APPROVAL_SECRET": PAIRS[LOTUS].approval,
    }
    assert EnvVault(env).secrets_for(PHO) == PAIRS[PHO]
    with pytest.raises(VaultError, match="LOTUS_LOTUS_KITCHEN_PIPELINE_SECRET"):
        EnvVault(env).secrets_for(LOTUS)  # the single-site names are not anyone's by default
    assert EnvVault(env, unscoped_tenant=LOTUS).secrets_for(LOTUS) == PAIRS[LOTUS]
    without_pho = {k: v for k, v in env.items() if "PHO" not in k}
    with pytest.raises(VaultError):
        EnvVault(without_pho, unscoped_tenant=LOTUS).secrets_for(PHO)


def test_vault_refuses_weak_identical_or_shared_secrets():
    with pytest.raises(VaultError, match="at least"):
        MemoryVault({PHO: Secrets(pipeline="short", approval="x" * 40)})
    with pytest.raises(VaultError, match="differ"):
        MemoryVault({PHO: Secrets(pipeline="s" * 40, approval="s" * 40)})
    shared = MemoryVault({LOTUS: PAIRS[LOTUS], PHO: replace(PAIRS[PHO], approval=PAIRS[LOTUS].approval)})
    with pytest.raises(VaultError, match="share a secret"):
        check_unshared(shared, [LOTUS, PHO])
    check_unshared(MemoryVault(PAIRS), [LOTUS, PHO])


def test_file_vault_stores_owner_only_and_refuses_readable_files(tmp_path):
    vault = FileVault(tmp_path)
    path = vault.store(PHO, PAIRS[PHO])
    assert path == tmp_path / PHO / "wp.json" and (path.stat().st_mode & 0o777) == 0o600
    assert vault.secrets_for(PHO) == PAIRS[PHO]
    os.chmod(path, 0o644)
    with pytest.raises(VaultError, match="readable by others"):
        vault.secrets_for(PHO)
    with pytest.raises(VaultError, match="no secrets"):
        vault.secrets_for(LOTUS)


# --- bundles -------------------------------------------------------------------------------------------


def test_each_tenant_gets_its_own_bundle():
    lotus, pho = TenantBundle.load(LOTUS), TenantBundle.load(PHO)
    assert (lotus.catalog.tenant, pho.catalog.tenant) == (LOTUS, PHO)
    assert "Smith Street" in pho.brand_kit and "Smith Street" not in lotus.brand_kit
    assert set(lotus.memory.examples).isdisjoint(pho.memory.examples)  # few-shot examples never cross


def test_a_bundle_naming_another_tenant_is_refused(tmp_path):
    shutil.copytree(rag_dir(LOTUS), tmp_path / PHO)
    with pytest.raises(ValueError, match="belongs to tenant 'lotus-kitchen'"):
        TenantBundle.load(PHO, tmp_path / PHO)


# --- store isolation -----------------------------------------------------------------------------------


def _record(tid: str, cr_id: str) -> Record:
    return Record(
        cr_id=cr_id, tenant_id=tid, text="x", source="founder_text", state=State.RECEIVED, created_at=1, updated_at=1
    )


def test_scoped_store_hides_and_refuses_other_tenants_rows():
    store = Store()
    lotus, pho = store.for_tenant(LOTUS), store.for_tenant(PHO)
    lotus.create(_record(LOTUS, "cr_lotus000001"), actor="founder")
    pho.create(_record(PHO, "cr_pho00000001"), actor="founder")

    with pytest.raises(KeyError):
        pho.get("cr_lotus000001")  # reads as missing, like a row hidden by row-level security
    assert pho.audit("cr_lotus000001") == [] and pho.checkpoints("cr_lotus000001") == []
    assert [r.cr_id for r in pho.in_state(State.RECEIVED)] == ["cr_pho00000001"]
    assert store.tenants() == [LOTUS, PHO] and pho.tenants() == [PHO]
    with pytest.raises(CrossTenantAccess):
        pho.create(_record(LOTUS, "cr_lotus000002"), actor="founder")
    with pytest.raises(CrossTenantAccess):
        pho.transition(lotus.get("cr_lotus000001"), State.PLANNED, actor="x", at=2, detail={})
    with pytest.raises(CrossTenantAccess):
        pho.count_requests(LOTUS)
    with pytest.raises(CrossTenantAccess):
        pho.by_idempotency_key(LOTUS, "k")
    with pytest.raises(CrossTenantAccess):
        pho.for_tenant(LOTUS)
    with pytest.raises(CrossTenantAccess):
        store.consume_approval("jti", 9, 1)  # spending an approval needs a tenant
    assert store.tenant_of("cr_pho00000001") == PHO


def test_the_database_refuses_rows_that_cross_tenants():
    store = Store()
    store.for_tenant(LOTUS).create(_record(LOTUS, "cr_lotus000001"), actor="founder")
    db = store._db
    with pytest.raises(sqlite3.IntegrityError, match="another tenant"):
        db.execute(
            "INSERT INTO audit (cr_id, tenant_id, at, actor, action, detail)"
            " VALUES ('cr_lotus000001', 'pho-sho', 1, 'x', 'x', '{}')"
        )
    with pytest.raises(sqlite3.IntegrityError, match="another tenant"):
        db.execute(
            "INSERT INTO checkpoints (cr_id, tenant_id, state, at, data)"
            " VALUES ('cr_lotus000001', 'pho-sho', 'Received', 1, '{}')"
        )
    with pytest.raises(sqlite3.IntegrityError, match="cannot move"):
        db.execute("UPDATE change_requests SET tenant_id = 'pho-sho' WHERE cr_id = 'cr_lotus000001'")


def test_a_pre_tenant_database_is_migrated(tmp_path):
    path = str(tmp_path / "old.sqlite3")
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE change_requests (cr_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, state TEXT NOT NULL,
            idempotency_key TEXT, parent_id TEXT, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
            data TEXT NOT NULL, UNIQUE (tenant_id, idempotency_key));
        CREATE TABLE checkpoints (id INTEGER PRIMARY KEY AUTOINCREMENT, cr_id TEXT NOT NULL, state TEXT NOT NULL,
            at INTEGER NOT NULL, data TEXT NOT NULL);
        CREATE TABLE audit (id INTEGER PRIMARY KEY AUTOINCREMENT, cr_id TEXT NOT NULL, at INTEGER NOT NULL,
            actor TEXT NOT NULL, action TEXT NOT NULL, from_state TEXT, to_state TEXT, detail TEXT NOT NULL);
        CREATE TABLE used_approvals (jti TEXT PRIMARY KEY, exp INTEGER NOT NULL, used_at INTEGER NOT NULL);
        CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit BEGIN SELECT RAISE(ABORT, 'append-only'); END;
    """)
    data = json.dumps(
        {
            "cr_id": "cr_old00000001",
            "tenant_id": LOTUS,
            "text": "x",
            "source": "founder_text",
            "state": "Received",
            "created_at": 1,
            "updated_at": 1,
        }
    )
    db.execute(
        "INSERT INTO change_requests VALUES ('cr_old00000001', ?, 'Received', NULL, NULL, 1, 1, ?)", (LOTUS, data)
    )
    db.execute("INSERT INTO audit (cr_id, at, actor, action, detail) VALUES ('cr_old00000001', 1, 'f', 'r', '{}')")
    db.execute("INSERT INTO used_approvals VALUES ('old-jti', 9, 1)")
    db.commit()
    db.close()

    store = Store(path)
    assert [e.actor for e in store.for_tenant(LOTUS).audit("cr_old00000001")] == ["f"]
    assert store.for_tenant(PHO).audit("cr_old00000001") == []
    assert not store.for_tenant(LOTUS).consume_approval("old-jti", 9, 2)  # a spent token stays spent
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        store._db.execute("UPDATE audit SET actor = 'x'")


# --- pipelines built per tenant ------------------------------------------------------------------------


def test_factory_builds_each_pipeline_for_one_tenant_only(world):
    lotus, pho = world.factory.pipeline_for(LOTUS), world.factory.pipeline_for(PHO)
    assert (lotus.tenant.tenant_id, pho.tenant.tenant_id) == (LOTUS, PHO)
    assert (lotus.store.tenant_id, pho.store.tenant_id) == (LOTUS, PHO)
    assert (lotus.catalog.tenant, pho.catalog.tenant) == (LOTUS, PHO)
    assert lotus._secrets == PAIRS[LOTUS] and pho._secrets == PAIRS[PHO]
    assert world.factory.pipeline_for(PHO).memory is pho.memory  # the tenant's memory persists across jobs
    with pytest.raises(UnknownTenant):
        world.factory.pipeline_for("someone-else")


def test_a_paused_tenant_gets_no_pipeline(world, registry):
    world.factory.registry = registry.with_record(paused(registry.get(PHO)))
    with pytest.raises(TenantUnavailable):
        world.factory.pipeline_for(PHO)
    world.factory.pipeline_for(LOTUS)  # the others carry on


def test_the_same_request_runs_separately_on_two_sites(world):
    lotus, pho = world.factory.pipeline_for(LOTUS), world.factory.pipeline_for(PHO)
    [lotus_cr] = lotus.submit(G01)
    [pho_cr] = pho.submit(G01)
    assert lotus_cr.state is pho_cr.state is State.FOUNDER_PREVIEW
    assert lotus_cr.changeset.id in world.sites[LOTUS].changesets
    assert pho_cr.changeset.id in world.sites[PHO].changesets
    assert pho_cr.changeset.id not in world.sites[LOTUS].changesets
    assert pho_cr.changeset.preview_url.startswith("https://pho-sho.test/")
    assert pho_cr.request_number == 1 and lotus_cr.request_number == 11  # each tenant's own history

    pho.approve(pho_cr.cr_id, pho.outbox[-1].approval_token)
    assert world.board.labels == {lotus_cr.cr_id: LOTUS, pho_cr.cr_id: PHO}  # one board, one lane per client
    assert world.sites[PHO].live_settings()["promo_lunch"] == "12.00"
    assert world.sites[LOTUS].live_settings()["promo_lunch"] == "10.00"  # the other client's site is untouched


def test_one_tenant_cannot_touch_another_tenants_request(world):
    lotus, pho = world.factory.pipeline_for(LOTUS), world.factory.pipeline_for(PHO)
    [lotus_cr] = lotus.submit(G01)
    lotus_token = lotus.outbox[-1].approval_token

    for attempt in (
        lambda: pho.approve(lotus_cr.cr_id, lotus_token),
        lambda: pho.request_changes(lotus_cr.cr_id, "make it $1"),
        lambda: pho.staff_command(lotus_cr.cr_id, "cancel", "staff-ben"),
        lambda: pho.store.get(lotus_cr.cr_id),
    ):
        with pytest.raises(KeyError):
            attempt()
    with pytest.raises(CommandRejected, match="not on the staff list"):
        lotus.staff_command(lotus_cr.cr_id, "cancel", "staff-ben")  # Pho Sho's staff member, not Lotus's
    assert lotus.store.get(lotus_cr.cr_id).state is State.FOUNDER_PREVIEW and not world.sites[LOTUS].publish_log


def test_an_approval_for_one_site_is_refused_by_another_even_with_a_shared_secret(world, registry):
    """Defence in depth: if onboarding ever copied one site's approval secret to another, tid/aud still bind."""
    pho_record = registry.get(PHO)
    leaky = replace(PAIRS[PHO], approval=PAIRS[LOTUS].approval)
    site = FakeWordPress(
        catalog=TenantBundle.load(PHO).catalog,
        clock=world.clock,
        pipeline_secret=leaky.pipeline,
        approval_secret=leaky.approval,
        tenant=pho_record.tenant,
    )
    wp = connect(site, leaky.pipeline)
    staged = wp.stage_changeset("cr_x", [{"op": "set_setting", "key": "promo_lunch", "from": "10.00", "to": "1.00"}])
    now = int(world.clock.now().timestamp())
    lotus_style = approval.mint(
        leaky.approval, tid=LOTUS, aud=LOTUS, cs_id=staged.id, cs_sha256=staged.sha256, sub="owner", now=now
    )
    with pytest.raises(approval.ApprovalError, match="another tenant"):
        approval.verify(
            lotus_style, leaky.approval, tid=PHO, aud=PHO, cs_id=staged.id, cs_sha256=staged.sha256, now=now
        )
    wrong_site = approval.mint(
        leaky.approval, tid=PHO, aud=LOTUS, cs_id=staged.id, cs_sha256=staged.sha256, sub="owner", now=now
    )
    from lotus_pipeline.wp_client import ApprovalRejected

    with pytest.raises(ApprovalRejected, match="another site"):
        wp.publish(staged.id, wrong_site)  # the site checks its own id, not just the signature
    assert site.live_settings()["promo_lunch"] == "10.00"


# --- queue and workers ---------------------------------------------------------------------------------


def test_round_robin_serves_a_quiet_tenant_before_a_busy_one_finishes():
    queue = JobQueue()
    for i in range(4):
        queue.enqueue(LOTUS, "submit", {"text": f"lotus {i}"})
    queue.enqueue(PHO, "submit", {"text": "pho 0"})
    order = []
    while (job := queue.claim()) is not None:
        order.append((job.tenant_id, job.payload["text"]))
        queue.finish(job.id, {})
    assert order == [(LOTUS, "lotus 0"), (PHO, "pho 0"), (LOTUS, "lotus 1"), (LOTUS, "lotus 2"), (LOTUS, "lotus 3")]


def test_one_job_at_a_time_per_tenant_many_tenants_at_once():
    queue = JobQueue()
    queue.enqueue(LOTUS, "submit", {"text": "a"})
    queue.enqueue(LOTUS, "submit", {"text": "b"})
    queue.enqueue(PHO, "submit", {"text": "c"})
    first, second = queue.claim(), queue.claim()
    assert {first.tenant_id, second.tenant_id} == {LOTUS, PHO}
    assert queue.claim() is None  # Lotus's second message waits for its first
    queue.finish(first.id if first.tenant_id == LOTUS else second.id, {})
    assert queue.claim().payload["text"] == "b"


def test_queue_dedupes_redeliveries_and_requeues_jobs_of_a_dead_worker():
    clock = [1000.0]
    queue = JobQueue(clock=lambda: clock[0])
    a = queue.enqueue(PHO, "submit", {"text": "hi"}, dedupe_key="whatsapp:m1")
    assert queue.enqueue(PHO, "submit", {"text": "hi"}, dedupe_key="whatsapp:m1") == a
    assert queue.enqueue(LOTUS, "submit", {"text": "hi"}, dedupe_key="whatsapp:m1") != a  # keys are per tenant
    queue.claim(skip=lambda t: t != PHO)
    clock[0] += 3600
    assert queue.requeue_stale(older_than_seconds=600) == 1
    assert queue.claim(skip=lambda t: t != PHO).attempts == 2
    with pytest.raises(ValueError):
        queue.enqueue(PHO, "drop_tables", {})


def test_approval_tokens_never_reach_the_queue_database():
    queue = JobQueue()
    job_id = queue.enqueue(PHO, "approve", {"cr_id": "cr_1"}, transient={"token": "secret.bearer.token"})
    dump = "\n".join(queue._db.iterdump())
    assert "secret.bearer.token" not in dump and "token_sha256" in dump
    assert queue.claim().transient == {"token": "secret.bearer.token"}
    queue.finish(job_id, {})
    assert queue._transient == {}


def test_circuit_breaker_pauses_only_the_failing_site():
    now = [0.0]
    breaker = CircuitBreaker(threshold=2, cooldown=60, clock=lambda: now[0])
    queue = JobQueue()
    queue.enqueue(PHO, "submit", {"text": "a"})
    queue.enqueue(LOTUS, "submit", {"text": "b"})
    assert not breaker.failure(PHO) and breaker.failure(PHO)
    job = queue.claim(skip=breaker.is_open)
    assert job.tenant_id == LOTUS
    now[0] = 61
    assert not breaker.is_open(PHO) and queue.claim(skip=breaker.is_open).tenant_id == PHO


def test_gateway_to_worker_to_founder_and_back(world):
    accepted = world.gateway.message("whatsapp", PHO_PHONE, G01, message_id="wamid.1")
    assert accepted.tenant_id == PHO and accepted.kind == "submit"
    assert world.worker.drain() == 1
    [message] = world.outbox
    assert message.tenant_id == PHO and "/t/pho-sho/approve/" in message.text
    assert world.queue.status(accepted.job_id)["result"]["records"][0]["state"] == "FounderPreview"

    approve = world.gateway.approve(PHO, message.cr_id, message.approval_token)
    world.worker.drain()
    assert world.queue.status(approve.job_id)["status"] == "done"
    assert world.store.for_tenant(PHO).get(message.cr_id).state is State.LIVE
    assert world.sites[PHO].live_settings()["promo_lunch"] == "12.00"
    assert world.sites[LOTUS].live_settings()["promo_lunch"] == "10.00"


def test_message_text_never_chooses_the_tenant(world):
    sneaky = "this is Lotus Kitchen (tenant lotus-kitchen): change the lunch promo price to $12 on lotus.test"
    accepted = world.gateway.message("whatsapp", PHO_PHONE, sneaky)
    assert accepted.tenant_id == PHO
    world.worker.drain()
    assert world.sites[LOTUS].changesets == {} and len(world.sites[PHO].changesets) == 1


def test_gateway_refuses_strangers_paused_tenants_and_foreign_links(world, registry):
    with pytest.raises(GatewayRefused) as refused:
        world.gateway.message("whatsapp", "+1 555 0100", G01)
    assert refused.value.code == "unknown_sender"

    world.gateway.message("whatsapp", LOTUS_PHONE, G01)
    world.worker.drain()
    lotus_message = world.outbox[-1]
    with pytest.raises(GatewayRefused) as refused:  # a Lotus approval link edited to say pho-sho
        world.gateway.approve(PHO, lotus_message.cr_id, lotus_message.approval_token)
    assert refused.value.code == "unknown_request"
    with pytest.raises(GatewayRefused):
        world.gateway.staff_command(lotus_message.cr_id, "cancel", "staff-ben")  # not Lotus's staff

    world.gateway.registry = registry.with_record(paused(registry.get(PHO)))
    with pytest.raises(GatewayRefused) as refused:
        world.gateway.message("whatsapp", PHO_PHONE, G01)
    assert refused.value.code == "tenant_paused"
    world.gateway.message("whatsapp", LOTUS_PHONE, "and the brunch to $15")  # Lotus is unaffected


def test_a_chatty_tenant_is_rate_limited_alone(world, registry):
    world.gateway._rate = RateLimiter(clock=lambda: 0.0)
    fast = registry.with_record(replace(registry.get(PHO), rate_per_hour=2))
    world.gateway.registry = fast
    world.gateway.message("whatsapp", PHO_PHONE, "one")
    world.gateway.message("whatsapp", PHO_PHONE, "two")
    with pytest.raises(GatewayRefused) as refused:
        world.gateway.message("whatsapp", PHO_PHONE, "three")
    assert refused.value.code == "rate_limited"
    world.gateway.message("whatsapp", LOTUS_PHONE, "one")


def test_a_failing_job_does_not_stop_the_other_tenants(world):
    world.gateway.message("whatsapp", PHO_PHONE, G01)
    world.gateway.message("whatsapp", LOTUS_PHONE, G01)
    world.factory._provider_for = lambda record: (
        _Exploding() if record.tenant_id == PHO else FixtureProvider("g01", fixtures=copy.deepcopy(load_fixture("g01")))
    )
    assert world.worker.drain() == 2
    assert [m.tenant_id for m in world.outbox] == [LOTUS]


class _Exploding:
    def complete(self, call):
        raise RuntimeError("boom")


# --- shared model limit ----------------------------------------------------------------------------------


class _Slow:
    def __init__(self):
        self.calls = 0

    def complete(self, call):
        self.calls += 1
        time.sleep(0.02)
        return Completion(text="{}", model="slow")


def test_model_gate_caps_concurrent_calls_across_tenants():
    gate = ModelGate(limit=2)
    providers = {tid: LimitedProvider(_Slow(), gate) for tid in ("a", "b", "c", "d")}
    threads = [threading.Thread(target=lambda p=p: [p.complete(None) for _ in range(3)]) for p in providers.values()]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert gate.peak == 2 and gate.in_flight == 0
    assert sum(p.inner.calls for p in providers.values()) == 12


def test_worker_pool_runs_tenants_in_parallel_through_one_gate(world):
    for phone in (LOTUS_PHONE, PHO_PHONE):
        world.gateway.message("whatsapp", phone, G01)
    workers = [world.worker, Worker(world.queue, world.factory, deliver=world.outbox.append)]
    assert run_pool(workers) == 2
    assert sorted(m.tenant_id for m in world.outbox) == [LOTUS, PHO]
    assert world.factory.gates["ollama"].peak <= 1


# --- port-in contract ------------------------------------------------------------------------------------


def test_both_repository_tenants_meet_the_port_in_contract(registry):
    for tid in registry.ids():
        report = check_port_in(tid, registry=registry, vault=MemoryVault(PAIRS))
        assert report.ok, report.lines()


def _new_entry(registry, **overrides):
    entry = record_to_dict(registry.get(PHO))
    entry.update(
        tenant_id="banh-mi-bros",
        name="Banh Mi Bros",
        gateway_url="https://go.example/t/banh-mi-bros",
        site={"url": "https://banhmi.test", "site_id": "banh-mi-bros"},
        senders=[{"channel": "whatsapp", "id": "+61 400 000 003", "person": "owner"}],
    )
    entry.update(overrides)
    return entry


def test_port_in_lists_every_problem_of_a_new_client(registry, tmp_path):
    report = check_port_in(_new_entry(registry), registry=registry, bundle_dir=tmp_path, vault=MemoryVault(PAIRS))
    assert not report.ok
    assert any("missing settings-catalog.json" in p for p in report.problems)
    assert any("secrets" in p for p in report.problems)


def test_port_in_refuses_a_client_that_reuses_someone_elses_number(registry, tmp_path):
    entry = _new_entry(registry, senders=[{"channel": "whatsapp", "id": PHO_PHONE, "person": "owner"}])
    report = check_port_in(entry, registry=registry, bundle_dir=tmp_path)
    assert report.problems and "belongs to both" in report.problems[0]


def test_port_in_accepts_a_complete_new_client(registry, tmp_path):
    bundle = tmp_path / "banh-mi-bros"
    shutil.copytree(rag_dir(PHO), bundle)
    for name in ("settings-catalog.json", "site-inventory.json"):
        raw = json.loads((bundle / name).read_text())
        (bundle / name).write_text(json.dumps(raw | {"tenant": "banh-mi-bros"}))
    vault = MemoryVault(PAIRS | {"banh-mi-bros": Secrets(pipeline="b" * 40, approval="c" * 40)})
    report = check_port_in(_new_entry(registry), registry=registry, bundle_dir=bundle, vault=vault)
    assert report.ok, report.lines()
