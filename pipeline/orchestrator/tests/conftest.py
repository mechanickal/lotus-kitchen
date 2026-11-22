from __future__ import annotations

import copy
from datetime import datetime

import pytest

from lotus_pipeline.catalog import Catalog
from lotus_pipeline.config import FixedClock, Secrets, Tenant
from lotus_pipeline.fake_wp import FakeWordPress, connect
from lotus_pipeline.llm import FixtureProvider, load_fixture
from lotus_pipeline.pipeline import Pipeline
from lotus_pipeline.state import Store

NOW = datetime.fromisoformat("2026-11-05T10:00:00+08:00")
SECRETS = Secrets(pipeline="test-pipeline-secret-0123456789abcdef", approval="test-approval-secret-0123456789abcdef")
TENANT = Tenant(prior_request_count=10, staff_member_ids=("staff-ana",))


@pytest.fixture
def catalog() -> Catalog:
    return Catalog.load(tenant="lotus-kitchen")


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(NOW)


@pytest.fixture
def site(catalog, clock) -> FakeWordPress:
    return FakeWordPress(
        catalog=catalog,
        clock=clock,
        pipeline_secret=SECRETS.pipeline,
        approval_secret=SECRETS.approval,
        tenant=TENANT,
    )


@pytest.fixture
def wp(site):
    return connect(site, SECRETS.pipeline)


@pytest.fixture
def make_pipeline(catalog, clock, wp):
    """Pipeline replaying a golden case's fixtures; `extend` appends extra outputs per agent."""

    def build(case_id: str, *, extend: dict | None = None, tenant: Tenant = TENANT, store: Store | None = None):
        fixtures = copy.deepcopy(load_fixture(case_id))
        for agent, outputs in (extend or {}).items():
            fixtures.setdefault(agent, []).extend(outputs)
        provider = FixtureProvider(case_id, fixtures=fixtures)
        pipeline = Pipeline(
            provider=provider,
            wp=wp,
            store=store or Store(),
            catalog=catalog,
            tenant=tenant,
            secrets_=SECRETS,
            clock=clock,
            sleep=lambda _seconds: None,
        )
        return pipeline, provider

    return build
