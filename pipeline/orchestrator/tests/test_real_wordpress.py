"""Opt-in integration test against a real WordPress running the lotus/v1 mu-plugin.

Skipped unless LOTUS_WP_URL, LOTUS_PIPELINE_SECRET and LOTUS_APPROVAL_SECRET are set, e.g.:

    pipeline/wordpress/dev-env.sh up
    eval "$(pipeline/wordpress/dev-env.sh env)"   # exports LOTUS_WP_URL and both secrets
    pytest tests/test_real_wordpress.py

It publishes a change and rolls it back, so point it at a disposable site only.
"""

import os

import pytest

from lotus_pipeline import approval
from lotus_pipeline.catalog import Catalog
from lotus_pipeline.config import Secrets, SystemClock, Tenant
from lotus_pipeline.llm import FixtureProvider
from lotus_pipeline.pipeline import Pipeline
from lotus_pipeline.state import State, Store
from lotus_pipeline.wp_client import ApprovalRejected, Conflict, InvalidChangeset, SignatureRejected, WordPressClient

URL = os.environ.get("LOTUS_WP_URL", "")
SITE_ID = os.environ.get("LOTUS_SITE_ID", "lotus-kitchen")
pytestmark = pytest.mark.skipif(not URL, reason="set LOTUS_WP_URL (and both secrets) to run against a real site")
OP = {"op": "set_setting", "key": "promo_lunch", "from": "10.00", "to": "12.00"}


@pytest.fixture
def secrets_():
    return Secrets.from_env()


@pytest.fixture(params=["pretty", "plain"])
def wp(request, secrets_):
    return WordPressClient(URL, secrets_.pipeline, rest_style=request.param)


def test_settings_and_typed_errors(wp, secrets_):
    settings = wp.get_settings()
    assert {"promo_lunch_note", "promo_brunch_note", "closure_until"} <= set(settings)
    if settings["promo_lunch"] != "10.00":
        pytest.skip("site is not at its seeded state (promo_lunch != 10.00)")

    with pytest.raises(InvalidChangeset) as invalid:
        wp.stage_changeset("cr_it_invalid", [OP | {"to": "abc"}])
    assert invalid.value.errors and invalid.value.errors[0]["op_index"] == 0
    with pytest.raises(Conflict):
        wp.stage_changeset("cr_it_conflict", [OP | {"from": "9.00"}])
    with pytest.raises(SignatureRejected):
        WordPressClient(URL, "x" * 64, rest_style="plain").get_settings()

    staged = wp.stage_changeset("cr_it_token", [OP])  # also proves both sides hash identically
    wrong = approval.mint(
        secrets_.approval,
        tid="lotus-kitchen",
        aud=SITE_ID,
        cs_id=staged.id,
        cs_sha256="0" * 64,
        sub="owner",
        now=_now(),
    )
    with pytest.raises(ApprovalRejected):
        wp.publish(staged.id, wrong)


def test_g01_full_lifecycle_on_real_wordpress(secrets_):
    wp = WordPressClient(URL, secrets_.pipeline)
    if wp.get_settings()["promo_lunch"] != "10.00":
        pytest.skip("site is not at its seeded state (promo_lunch != 10.00)")
    pipeline = Pipeline(
        provider=FixtureProvider("g01"),
        wp=wp,
        store=Store(),
        catalog=Catalog.load(tenant="lotus-kitchen"),
        tenant=Tenant(site_url=URL, site_id=SITE_ID, prior_request_count=10),
        secrets_=secrets_,
        clock=SystemClock(),
    )
    [record] = pipeline.submit("change the lunch promo price to $12")
    assert record.state is State.FOUNDER_PREVIEW, record.escalation
    assert all(check.passed for check in record.verdict.checks), record.verdict.checks

    preview = wp.fetch(record.changeset.preview_url)
    assert "$12" in preview.text and "noindex" in preview.headers.get("x-robots-tag", "")

    pipeline.approve(record.cr_id, pipeline.outbox[-1].approval_token)
    assert pipeline.store.get(record.cr_id).state is State.LIVE
    assert "$12" in wp.fetch(URL + "/").text

    pipeline.undo(record.cr_id, actor="founder:owner")
    assert pipeline.store.get(record.cr_id).state is State.ROLLED_BACK
    assert wp.get_settings()["promo_lunch"] == "10.00"


def _now() -> int:
    return int(SystemClock().now().timestamp())
