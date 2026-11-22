"""The signed client against the in-process fake: every typed error in the contract."""

import json

import pytest

from lotus_pipeline import approval
from lotus_pipeline.fake_wp import FakeWordPress
from lotus_pipeline.wp_client import (
    ApprovalRejected,
    Busy,
    Conflict,
    HashMismatch,
    HttpResponse,
    InvalidChangeset,
    NotConfigured,
    OffSiteUrl,
    SignatureRejected,
    WordPressClient,
)

from .conftest import SECRETS

OP = {"op": "set_setting", "key": "promo_lunch", "from": "10.00", "to": "12.00"}


def _client(site, **kwargs):
    kwargs.setdefault("clock", lambda: site.clock.now().timestamp())
    kwargs.setdefault("transport", site)
    return WordPressClient(site.home_url, kwargs.pop("secret", SECRETS.pipeline), **kwargs)


def _token(site, staged, **overrides):
    args = {
        "tid": site.tenant.tenant_id,
        "aud": site.tenant.site_id,
        "cs_id": staged.id,
        "cs_sha256": staged.sha256,
        "sub": "owner",
        "now": int(site.clock.now().timestamp()),
    }
    return approval.mint(SECRETS.approval, **(args | overrides))


def test_settings_merge_theme_defaults_with_live_option(site, wp):
    site.option["hero_title"] = "Winter Warmers"
    settings = wp.get_settings()
    assert (
        settings["hero_title"] == "Winter Warmers"
        and settings["promo_lunch_note"] == "Mon–Fri, 11am–2pm. Main plus drink."
    )


def test_plain_permalinks_use_rest_route(site):
    seen = []

    def spy(method, url, headers, body):
        seen.append(url)
        return site(method, url, headers, body)

    client = WordPressClient(
        site.home_url, SECRETS.pipeline, rest_style="plain", transport=spy, clock=lambda: site.clock.now().timestamp()
    )
    staged = client.stage_changeset("cr_plain", [OP])
    assert seen[-1] == "https://lotus.test/?rest_route=/lotus/v1/changesets"
    assert client.get_changeset(staged.id)["status"] == "staged"


def test_not_configured_is_503(catalog, clock):
    site = FakeWordPress(catalog=catalog, clock=clock, pipeline_secret=None, approval_secret=None)
    with pytest.raises(NotConfigured):
        _client(site).get_settings()


def test_stale_replayed_and_forged_requests_are_401(site):
    with pytest.raises(SignatureRejected) as stale:
        _client(site, clock=lambda: site.clock.now().timestamp() + 301).get_settings()
    assert stale.value.code == "lotus_stale"

    fixed_nonce = _client(site, nonce_factory=lambda: "ab" * 16)
    fixed_nonce.get_settings()
    with pytest.raises(SignatureRejected) as replay:
        fixed_nonce.get_settings()
    assert replay.value.code == "lotus_replay"

    with pytest.raises(SignatureRejected) as forged:
        _client(site, secret="not-the-secret-0123456789abcdef!!").get_settings()
    assert forged.value.code == "lotus_bad_signature"


def test_invalid_ops_are_400_with_contract_error_details(wp):
    bad = [
        OP | {"to": "abc"},
        {"op": "set_setting", "key": "cta_url", "from": "/book/", "to": "//evil.com"},
        {"op": "drop_table"},
    ]
    with pytest.raises(InvalidChangeset) as error:
        wp.stage_changeset("cr_bad", bad)
    assert error.value.errors == [
        {"op_index": 0, "field": "to", "reason": "bad_format"},
        {"op_index": 1, "field": "to", "reason": "url_not_allowed"},
        {"op_index": 2, "field": "op", "reason": "unknown_op"},
    ]


def test_stale_from_is_409_conflict(wp):
    with pytest.raises(Conflict) as error:
        wp.stage_changeset("cr_stale", [OP | {"from": "9.00"}])
    assert error.value.code == "lotus_conflict"
    [detail] = error.value.data["errors"]  # same shape as the plugin's 409
    assert (detail["op_index"], detail["field"]) == (0, "from") and '"10.00"' in detail["reason"]


def test_client_refuses_a_hash_it_did_not_compute(site):
    def tampering(method, url, headers, body):
        response = site(method, url, headers, body)
        if response.status == 201:
            data = json.loads(response.body) | {"sha256": "0" * 64}
            return HttpResponse(201, response.headers, json.dumps(data).encode())
        return response

    client = WordPressClient(
        site.home_url, SECRETS.pipeline, transport=tampering, clock=lambda: site.clock.now().timestamp()
    )
    with pytest.raises(HashMismatch):
        client.stage_changeset("cr_tamper", [OP])


def test_preview_is_private_and_expires(site, wp, clock):
    staged = wp.stage_changeset("cr_preview", [OP])
    preview = wp.fetch(staged.preview_url)
    assert "$12" in preview.text
    assert preview.headers["x-robots-tag"] == "noindex" and preview.headers["cache-control"] == "no-store"
    assert "$10" in wp.fetch(site.home_url + "/").text

    bogus = wp.fetch(site.home_url + "/?lotus_preview=" + "f" * 64)
    assert bogus.status == 200 and "$10" in bogus.text and "x-robots-tag" not in bogus.headers

    clock.advance(24 * 3600)
    assert "$10" in wp.fetch(staged.preview_url).text


def test_publish_requires_a_bound_unused_approval(site, wp):
    staged = wp.stage_changeset("cr_publish", [OP])
    other = wp.stage_changeset("cr_other", [OP | {"to": "13.00"}])
    for token in ("", "not.a.jwt", _token(site, other), _token(site, staged, cs_sha256="0" * 64)):
        with pytest.raises(ApprovalRejected) as error:
            wp.publish(staged.id, token)
        assert error.value.code == "lotus_approval_invalid"
    assert site.live_settings()["promo_lunch"] == "10.00"

    token = _token(site, staged)
    assert wp.publish(staged.id, token)["status"] == "published"
    assert site.live_settings()["promo_lunch"] == "12.00"
    with pytest.raises(ApprovalRejected) as replay:
        wp.publish(staged.id, token)
    assert replay.value.code == "lotus_approval_replay"


def test_publish_refuses_drift_and_bad_state(site, wp):
    staged = wp.stage_changeset("cr_drift", [OP])
    site.option["promo_lunch"] = "11.00"  # someone edited the site after staging
    with pytest.raises(Conflict) as drift:
        wp.publish(staged.id, _token(site, staged))
    assert drift.value.code == "lotus_conflict" and site.live_settings()["promo_lunch"] == "11.00"
    with pytest.raises(Conflict) as bad_state:
        wp.rollback(staged.id)
    assert bad_state.value.code == "lotus_bad_state"


def test_rollback_restores_snapshot_and_post_revisions(site, wp):
    content = "<!-- wp:paragraph --><p>Lunch is back.</p><!-- /wp:paragraph -->"
    ops = [OP, {"op": "upsert_post_blocks", "post_id": 41, "base_rev": 141, "content": content}]
    staged = wp.stage_changeset("cr_rb", ops)
    wp.publish(staged.id, _token(site, staged))
    assert site.posts[41].content == content and site.posts[41].latest_revision > 141
    assert wp.rollback(staged.id)["status"] == "rolled_back"
    assert site.live_settings()["promo_lunch"] == "10.00" and "$10 lunch set" in site.posts[41].content
    audit = [entry["action"] for entry in site.changesets[staged.id].audit]
    assert audit == ["staged", "published", "rolled_back"]
    assert wp.get_changeset(staged.id)["status"] == "rolled_back"


def test_public_reads_for_context(wp):
    assert [ref.post_id for ref in wp.search_content("menu")] == [7, 8, 9]
    post = wp.get_post(41)
    assert post.subtype == "post" and post.latest_revision == 141 and "$10 lunch set" in post.text


def _respond(site, rewrite):
    """A transport that passes requests to the fake site and lets a test rewrite responses."""

    def transport(method, url, headers, body):
        return rewrite(url, site(method, url, headers, body))

    return _client(site, transport=transport)


def test_preview_url_is_built_from_the_site_not_taken_from_the_response(site):
    def redirect_preview(url, response):
        if response.status == 201:
            data = json.loads(response.body) | {"preview_url": "http://169.254.169.254/latest/meta-data/"}
            return HttpResponse(201, response.headers, json.dumps(data).encode())
        return response

    staged = _respond(site, redirect_preview).stage_changeset("cr_ssrf", [OP])
    assert staged.preview_url.startswith(site.home_url + "/?lotus_preview=")


def test_fetch_never_leaves_the_site(site, wp):
    with pytest.raises(OffSiteUrl):
        wp.fetch("http://127.0.0.1:18902/latest/meta-data/iam/security-credentials/")

    def redirect(url, response):
        target = "/lunch-menu/" if url.endswith("/moved/") else "http://internal.example/admin"
        return HttpResponse(302, {"location": target}, b"") if "/moved/" in url or "/away/" in url else response

    client = _respond(site, redirect)
    assert client.fetch(site.home_url + "/moved/").status == 200  # same-site redirects are followed
    with pytest.raises(OffSiteUrl):
        client.fetch(site.home_url + "/away/")


def test_busy_is_retryable_and_not_configured_is_not(site):
    def answer(code):
        body = json.dumps({"code": code, "message": "", "data": {"status": 503}}).encode()
        return _respond(site, lambda url, response: HttpResponse(503, {}, body))

    with pytest.raises(Busy):
        answer("lotus_busy").get_settings()
    with pytest.raises(NotConfigured):
        answer("lotus_not_configured").get_settings()


def test_a_refused_publish_does_not_spend_the_approval(site, wp):
    staged = wp.stage_changeset("cr_retry", [OP])
    token = _token(site, staged)
    site.option["promo_lunch"] = "11.00"
    with pytest.raises(Conflict):
        wp.publish(staged.id, token)
    site.option["promo_lunch"] = "10.00"
    assert wp.publish(staged.id, token)["status"] == "published"


def test_publish_after_the_preview_expired_is_refused(site, wp, clock):
    staged = wp.stage_changeset("cr_late", [OP])
    clock.advance(24 * 3600)
    with pytest.raises(Conflict) as error:
        wp.publish(staged.id, _token(site, staged))
    assert error.value.code == "lotus_preview_expired" and site.live_settings()["promo_lunch"] == "10.00"


def test_rollback_refuses_to_undo_a_later_change(site, wp):
    first = wp.stage_changeset("cr_a", [OP])
    wp.publish(first.id, _token(site, first))
    second = wp.stage_changeset("cr_b", [OP | {"from": "12.00", "to": "13.00"}])
    wp.publish(second.id, _token(site, second))
    with pytest.raises(Conflict) as error:
        wp.rollback(first.id)
    assert error.value.code == "lotus_conflict" and site.live_settings()["promo_lunch"] == "13.00"
    wp.rollback(second.id)
    wp.rollback(first.id)
    assert site.live_settings()["promo_lunch"] == "10.00"


def test_content_edited_without_a_new_revision_is_a_conflict(site, wp):
    content = "<!-- wp:paragraph --><p>Bot copy.</p><!-- /wp:paragraph -->"
    staged = wp.stage_changeset(
        "cr_aba", [{"op": "upsert_post_blocks", "post_id": 41, "base_rev": 141, "content": content}]
    )
    site.posts[41].content = "<!-- wp:paragraph --><p>HUMAN: closed on Mondays.</p><!-- /wp:paragraph -->"
    with pytest.raises(Conflict) as error:
        wp.publish(staged.id, _token(site, staged))
    assert error.value.data["errors"][0]["field"] == "base_rev" and "HUMAN" in site.posts[41].content
