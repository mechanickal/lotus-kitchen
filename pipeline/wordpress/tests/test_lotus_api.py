"""Integration tests for the lotus/v1 mu-plugin, run against a real WordPress by run.sh.

Every test reads live values first and rolls back what it publishes, so tests are order-independent.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import pathlib
import re
import subprocess
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

from lotus_client import LotusClient, approval_token, changeset_sha256, http

WP_URL = os.environ["LOTUS_WP_URL"]
SITE_DIR = os.environ["LOTUS_WP_SITE"]
PIPELINE_SECRET = os.environ["LOTUS_PIPELINE_SECRET"]
APPROVAL_SECRET = os.environ["LOTUS_APPROVAL_SECRET"]
UNCONFIGURED_URL = os.environ.get("LOTUS_WP_URL_UNCONFIGURED")

HERE = pathlib.Path(__file__).resolve().parent
CATALOG = json.loads((HERE.parents[2] / "docs/ai-agency/rag/lotus-kitchen/settings-catalog.json").read_text())
LIVE_KEYS = {s["key"] for s in CATALOG["settings"] if s["status"] == "live"}


def wp_state(command: str, *args: object) -> object:
    """Reads state the API does not expose, straight from WordPress (see wp_state.php)."""
    result = subprocess.run(
        ["php", str(HERE / "wp_state.php"), SITE_DIR, command, *map(str, args)],
        check=True, capture_output=True, text=True,
    )
    return json.loads(result.stdout)


def prices(html: str) -> list[str]:
    return re.findall(r'class="price">([^<]*)<', html)


def page(path: str, preview_token: str | None = None):
    query = f"?lotus_preview={preview_token}" if preview_token else ""
    return http("GET", f"{WP_URL}{path}{query}")


def paragraph(text: str) -> str:
    return f"<!-- wp:paragraph --><p>{text}</p><!-- /wp:paragraph -->"


class LotusTestCase(unittest.TestCase):
    client = LotusClient(WP_URL, PIPELINE_SECRET)

    def live(self) -> dict[str, str]:
        response = self.client.get_settings()
        self.assertEqual(response.status, 200, response.text)
        return response.json()["settings"]

    def set_op(self, key: str, to: str, **overrides: object) -> dict:
        return {"op": "set_setting", "key": key, "from": self.live()[key], "to": to, **overrides}

    def stage(self, *ops: dict) -> dict:
        response = self.client.stage(list(ops))
        self.assertEqual(response.status, 201, response.text)
        return response.json()

    def approve(self, staged: dict, **claims: object) -> str:
        return approval_token(APPROVAL_SECRET, staged["id"], staged["sha256"], **claims)

    def publish(self, staged: dict) -> dict:
        response = self.client.publish(staged["id"], self.approve(staged))
        self.assertEqual(response.status, 200, response.text)
        self.addCleanup(self.roll_back_if_published, staged["id"])
        return response.json()

    def roll_back_if_published(self, cs_id: str) -> None:
        if self.client.get_changeset(cs_id).json()["status"] == "published":
            self.assertEqual(self.client.rollback(cs_id).status, 200)

    def assertError(self, response, status: int, code: str) -> None:
        self.assertEqual((response.status, response.code), (status, code), response.text)

    def assertInvalid(self, ops: list, field: str, op_index: int = 0) -> None:
        response = self.client.stage(ops)
        self.assertError(response, 400, "lotus_invalid")
        errors = response.json()["data"]["errors"]
        self.assertIn((op_index, field), [(e["op_index"], e["field"]) for e in errors], errors)


class SigningTests(LotusTestCase):
    def test_settings_returns_every_live_catalog_key_as_strings(self):
        body = self.client.get_settings().json()
        self.assertEqual(body["schema_version"], CATALOG["schema_version"])
        self.assertEqual(set(body["settings"]), LIVE_KEYS)
        self.assertTrue(all(isinstance(v, str) for v in body["settings"].values()))
        self.assertEqual(body["settings"]["promo_lunch_note"], "Mon–Fri, 11am–2pm. Main plus drink.")

    def test_rest_route_query_form_signs_the_same_route(self):
        plain = LotusClient(WP_URL, PIPELINE_SECRET, rest_route=True).get_settings()
        self.assertEqual(plain.status, 200, plain.text)
        self.assertEqual(plain.json(), self.client.get_settings().json())

    def test_unsigned_request_is_rejected(self):
        self.assertError(self.client.request("GET", "/lotus/v1/settings", signed=False), 401, "lotus_bad_signature")

    def test_signature_with_wrong_secret_is_rejected(self):
        response = self.client.request("GET", "/lotus/v1/settings", secret="x" * 64)
        self.assertError(response, 401, "lotus_bad_signature")

    def test_signature_is_bound_to_body_and_route(self):
        tampered = self.client.request(
            "POST", "/lotus/v1/changesets", {"cr_id": "cr_x", "ops": []}, signed_body=b'{"cr_id":"cr_x"}'
        )
        self.assertError(tampered, 401, "lotus_bad_signature")
        other_route = self.client.request("GET", "/lotus/v1/settings", signed_route="/lotus/v1/changesets")
        self.assertError(other_route, 401, "lotus_bad_signature")

    def test_unknown_key_id_is_rejected(self):
        response = self.client.request("GET", "/lotus/v1/settings", key_id="rotated-2027")
        self.assertError(response, 401, "lotus_bad_signature")

    def test_stale_timestamp_is_rejected(self):
        # +302, not +301: the server's clock can tick once between signing and checking, which would make it 300.
        for skew in (-301, 302):
            with self.subTest(skew=skew):
                response = self.client.request("GET", "/lotus/v1/settings", timestamp=int(time.time()) + skew)
                self.assertError(response, 401, "lotus_stale")

    def test_replayed_nonce_is_rejected(self):
        signing = {"timestamp": int(time.time()), "nonce": os.urandom(16).hex()}
        self.assertEqual(self.client.request("GET", "/lotus/v1/settings", **signing).status, 200)
        self.assertError(self.client.request("GET", "/lotus/v1/settings", **signing), 401, "lotus_replay")

    def test_concurrent_copies_of_one_signed_request_are_accepted_once(self):
        signing = {"timestamp": int(time.time()), "nonce": os.urandom(16).hex()}
        payload = {"cr_id": "cr_replay", "ops": [self.set_op("hero_sub", "Replayed request")]}
        with ThreadPoolExecutor(max_workers=8) as pool:  # php -S runs 4 workers, so these truly overlap
            responses = list(pool.map(lambda _: self.client.request("POST", "/lotus/v1/changesets", payload, **signing), range(8)))
        self.assertEqual(sorted(r.status for r in responses), [201] + [401] * 7, [r.text for r in responses])

    def test_unsigned_query_parameters_and_method_overrides_are_rejected(self):
        staged = self.stage(self.set_op("hero_sub", "Query tampering"))
        # WordPress merges ?id= over the route's id, so it must not be able to redirect a signed call.
        retargeted = self.client.request("GET", f"/lotus/v1/changesets/{staged['id']}", query={"id": "cs_000000000000"})
        self.assertError(retargeted, 401, "lotus_bad_signature")
        overridden = self.client.request("GET", "/lotus/v1/settings", query={"_method": "POST"})
        self.assertError(overridden, 401, "lotus_bad_signature")
        header_override = self.client.request("GET", "/lotus/v1/settings", headers={"X-HTTP-Method-Override": "POST"})
        self.assertError(header_override, 401, "lotus_bad_signature")

    def test_signed_requests_pass_rest_requires_login_hardening(self):
        wp_state("require-rest-login", 1)
        self.addCleanup(wp_state, "require-rest-login", 0)
        self.assertError(http("GET", f"{WP_URL}/?rest_route=/wp/v2/users/me"), 401, "rest_not_logged_in")
        self.assertEqual(self.client.get_settings().status, 200)
        self.assertError(self.client.request("GET", "/lotus/v1/settings", signed=False), 401, "lotus_bad_signature")

    @unittest.skipUnless(UNCONFIGURED_URL, "needs a server without LOTUS_PIPELINE_SECRET (run.sh starts one)")
    def test_missing_secret_constant_returns_503_on_every_signed_route(self):
        unconfigured = LotusClient(UNCONFIGURED_URL, PIPELINE_SECRET, rest_route=True)
        self.assertError(unconfigured.get_settings(), 503, "lotus_not_configured")
        self.assertError(unconfigured.stage([self.set_op("promo_lunch", "12.00")]), 503, "lotus_not_configured")
        self.assertError(unconfigured.rollback("cs_000000000000"), 503, "lotus_not_configured")


class ValidationTests(LotusTestCase):
    def test_invalid_setting_values_are_rejected(self):
        cases = [
            ("promo_lunch", "abc"),
            ("promo_lunch", "999.00"),
            ("promo_lunch", "0.50"),
            ("promo_lunch", "12.5"),
            ("promo_lunch", "12.00\n"),
            ("cta_url", "javascript:alert(1)"),
            ("cta_url", "//evil.com"),
            ("cta_url", "https://evil.com"),
            ("cta_url", "http://chope.co/lotus"),
            ("cta_url", "https://chope.co.evil.com/"),
            ("cta_url", "https://lotuskitchen.sg@evil.com/"),
            ("cta_url", "/\\evil.com"),
            ("hero_title", "<b>Winter</b> Warmers"),
            ("hero_title", "x" * 41),
            ("hours", ""),
            ("hours", "Mon–Sun  11am–10pm"),
            ("closure_until", "2026-02-30"),
            ("closure_until", "8 Nov 2026"),
        ]
        for key, value in cases:
            with self.subTest(key=key, value=value):
                self.assertInvalid([self.set_op(key, value)], "to")

    def test_boundary_values_are_accepted(self):
        cases = [
            ("promo_lunch", "1.00"),
            ("promo_lunch", "200.00"),
            ("cta_url", "https://www.chope.co/lotus"),
            ("cta_url", "https://wa.me/6560000000"),
            ("cta_url", "/book/?from=home"),
            ("closure_until", "2026-11-08"),
            ("closure", ""),
            ("promo_lunch_note", "Mon–Fri, 11:30am–2:30pm. Main plus drink."),
        ]
        for key, value in cases:
            with self.subTest(key=key, value=value):
                self.stage(self.set_op(key, value))

    def test_unknown_setting_key_is_rejected(self):
        self.assertInvalid([{"op": "set_setting", "key": "footer_html", "from": "", "to": "hi"}], "key")

    def test_malformed_requests_are_rejected(self):
        valid = self.set_op("promo_lunch", "12.00")
        cases = {
            "no ops": ([], "ops", -1),
            "21 ops": ([valid] * 21, "ops", -1),
            "unknown op": ([{"op": "delete_post", "post_id": 41}], "op", 0),
            "missing from": ([{k: v for k, v in valid.items() if k != "from"}], "from", 0),
            "extra field": ([{**valid, "evidence": ["settings:promo_lunch"]}], "evidence", 0),
            "op is a list": ([["set_setting"]], "op", 0),
            "float post_id": ([{"op": "set_post_meta", "post_id": 4.0, "key": "lotus_meta_desc", "from": "", "to": "x"}], "post_id", 0),
            "string base_rev": ([{"op": "upsert_post_blocks", "post_id": 41, "base_rev": "0", "content": paragraph("x")}], "base_rev", 0),
        }
        for name, (ops, field, op_index) in cases.items():
            with self.subTest(name):
                self.assertInvalid(ops, field, op_index)

        no_cr_id = self.client.request("POST", "/lotus/v1/changesets", {"ops": [valid]})
        self.assertError(no_cr_id, 400, "lotus_invalid")
        not_an_object = self.client.request("POST", "/lotus/v1/changesets", [valid])
        self.assertError(not_an_object, 400, "lotus_invalid")
        # WordPress core rejects malformed JSON while routing, before any plugin code runs.
        not_json = self.client.request("POST", "/lotus/v1/changesets", raw_body=b"{not json")
        self.assertError(not_json, 400, "rest_invalid_json")

    def test_disallowed_blocks_and_markup_are_rejected(self):
        cases = {
            "core/html block": "<!-- wp:html --><p>hi</p><!-- /wp:html -->",
            "freeform HTML": "<p>No block delimiters</p>",
            "HTML between blocks": paragraph("ok") + "<div>loose</div>",
            "script": "<!-- wp:paragraph --><p>hi<script>alert(1)</script></p><!-- /wp:paragraph -->",
            "event handler": '<!-- wp:image --><figure class="wp-block-image"><img src="/a.jpg" onerror="alert(1)"/></figure><!-- /wp:image -->',
            "style attribute": '<!-- wp:paragraph --><p style="display:none">hi</p><!-- /wp:paragraph -->',
            "nested core/html": "<!-- wp:quote --><blockquote class=\"wp-block-quote\"><!-- wp:html --><b>x</b><!-- /wp:html --></blockquote><!-- /wp:quote -->",
            "style block attribute": '<!-- wp:paragraph {"style":{"color":{"text":"#fff"}}} --><p>hi</p><!-- /wp:paragraph -->',
            "javascript: link": paragraph('<a href="javascript:alert(1)">hi</a>'),
            "entity-encoded javascript: link": paragraph('<a href="jav&#x61;script:alert(1)">hi</a>'),
            "data: image": '<!-- wp:image --><figure class="wp-block-image"><img src="data:image/svg+xml;base64,PHN2Zz4=" alt=""/></figure><!-- /wp:image -->',
            "tags a paragraph does not produce": paragraph('<div><h1>FREE LUNCH</h1><table><tr><td>x</td></tr></table><textarea name="card"></textarea></div>'),
            "heading inside a separator": '<!-- wp:separator --><h2>Sale</h2><!-- /wp:separator -->',
            "other shortcode in a paragraph": paragraph("Hi [gallery ids=\"1\"]"),
            "other shortcode in core/shortcode": "<!-- wp:shortcode -->[embed]https://evil.example/x[/embed]<!-- /wp:shortcode -->",
            "off-site link": paragraph('<a href="https://evil.example/login">Re-confirm your booking</a>'),
            "third-party image": '<!-- wp:image --><figure class="wp-block-image"><img src="https://tracker.example/p.gif" alt=""/></figure><!-- /wp:image -->',
            "className block attribute": '<!-- wp:paragraph {"className":"screen-reader-text"} --><p class="screen-reader-text">hidden</p><!-- /wp:paragraph -->',
            "class that hides text": '<!-- wp:paragraph --><p class="screen-reader-text">hidden</p><!-- /wp:paragraph -->',
        }
        for name, content in cases.items():
            with self.subTest(name):
                self.assertInvalid([{"op": "upsert_post_blocks", "post_id": 41, "base_rev": 0, "content": content}], "content")

    def test_allowed_markup_is_accepted(self):
        content = "".join([
            '<!-- wp:heading {"level":3} --><h3 class="wp-block-heading">Lunch <em>is</em> back</h3><!-- /wp:heading -->',
            paragraph('Book at <a href="/book/">our table page</a> or <a href="https://wa.me/6560000000">WhatsApp</a> &#91;new&#93;'),
            '<!-- wp:list --><ul class="wp-block-list"><!-- wp:list-item --><li>Laksa</li><!-- /wp:list-item --></ul><!-- /wp:list -->',
            '<!-- wp:quote --><blockquote class="wp-block-quote">' + paragraph("Great") + "<cite>A guest</cite></blockquote><!-- /wp:quote -->",
            '<!-- wp:image {"id":5} --><figure class="wp-block-image"><img src="/wp-content/uploads/laksa.jpg" alt="Laksa" class="wp-image-5"/></figure><!-- /wp:image -->',
            '<!-- wp:shortcode -->[lotus_promo type="lunch"]<!-- /wp:shortcode -->',
            '<!-- wp:separator --><hr class="wp-block-separator has-alpha-channel-opacity"/><!-- /wp:separator -->',
        ])
        self.stage({"op": "upsert_post_blocks", "post_id": 41, "base_rev": wp_state("post", 41)["latest_revision"], "content": content})

    def test_post_open_in_the_editor_is_a_conflict(self):
        page_id = wp_state("page-id", "lunch-menu")
        wp_state("lock-post", page_id)
        self.addCleanup(wp_state, "unlock-post", page_id)
        current = wp_state("post", page_id)["meta_desc"]
        response = self.client.stage([{"op": "set_post_meta", "post_id": page_id, "key": "lotus_meta_desc", "from": current, "to": "Weekday lunch sets"}])
        self.assertError(response, 409, "lotus_conflict")
        self.assertEqual(response.json()["data"]["errors"][0]["field"], "post_id")

    def test_block_edits_need_revisions(self):
        post_id = wp_state("new-post", "publish")
        self.addCleanup(wp_state, "trash-post", post_id)
        wp_state("flag-post", post_id, "no_revisions")
        self.assertInvalid([{"op": "upsert_post_blocks", "post_id": post_id, "base_rev": 0, "content": paragraph("Hello")}], "base_rev")

    def test_meta_description_must_be_short_plain_text(self):
        page_id = wp_state("page-id", "lunch-menu")
        current = wp_state("post", page_id)["meta_desc"]
        for value in ("x" * 156, "<b>Lunch</b>", "Lunch  deals", " Lunch"):
            with self.subTest(value=value):
                self.assertInvalid([{"op": "set_post_meta", "post_id": page_id, "key": "lotus_meta_desc", "from": current, "to": value}], "to")
        self.assertInvalid([{"op": "set_post_meta", "post_id": 999999, "key": "lotus_meta_desc", "from": "", "to": "x"}], "post_id")

    def test_stale_from_is_a_conflict_at_stage(self):
        live = self.live()["promo_lunch"]
        response = self.client.stage([self.set_op("promo_lunch", "12.00", **{"from": "11.00"})])
        self.assertError(response, 409, "lotus_conflict")
        self.assertEqual(response.json()["data"]["errors"][0]["field"], "from")
        self.assertIn(json.dumps(live), response.json()["data"]["errors"][0]["reason"])

    def test_base_rev_matches_core_rest_predecessor_version(self):
        # The orchestrator reads base_rev from core REST without credentials, so an autosave
        # (which core counts as the newest revision) must not make every stage a conflict.
        post_id = wp_state("new-post", "publish")  # core REST only shows published posts to anonymous readers
        self.addCleanup(wp_state, "trash-post", post_id)
        autosave_id = wp_state("autosave", post_id)
        links = http("GET", f"{WP_URL}/?rest_route=/wp/v2/posts/{post_id}").json()["_links"]
        self.assertEqual(links["predecessor-version"][0]["id"], autosave_id)
        self.assertEqual(wp_state("post", post_id)["latest_revision"], autosave_id)
        self.stage({"op": "upsert_post_blocks", "post_id": post_id, "base_rev": autosave_id, "content": paragraph("Hello")})

    def test_stale_base_rev_is_a_conflict_at_stage(self):
        response = self.client.stage([{"op": "upsert_post_blocks", "post_id": 41, "base_rev": 999999, "content": paragraph("x")}])
        self.assertError(response, 409, "lotus_conflict")
        self.assertEqual(response.json()["data"]["errors"][0]["field"], "base_rev")


class LifecycleTests(LotusTestCase):
    def test_stage_preview_publish_rollback(self):
        ops = [
            self.set_op("promo_lunch", "12.00"),
            self.set_op("promo_lunch_note", "Mon–Fri, 11:30am–2:30pm. Main plus drink."),
            self.set_op("cta_url", "/book/?from=promo"),
        ]
        staged = self.stage(*ops)

        # Stage: contract fields, and the server hash equals the locally computed canonical hash.
        self.assertRegex(staged["id"], r"^cs_[0-9a-f]{12}$")
        self.assertEqual(staged["sha256"], changeset_sha256(ops))
        self.assertEqual(staged["status"], "staged")
        self.assertRegex(staged["preview_token"], r"^[0-9a-f]{64}$")
        self.assertEqual(staged["preview_url"], f"{WP_URL}/?lotus_preview={staged['preview_token']}")
        self.assertAlmostEqual(staged["expires_at"], time.time() + 86400, delta=60)
        record = self.client.get_changeset(staged["id"]).json()
        self.assertEqual(
            {k: record[k] for k in ("id", "cr_id", "sha256", "status", "ops", "published_at")},
            {"id": staged["id"], "cr_id": "cr_test", "sha256": staged["sha256"], "status": "staged", "ops": ops, "published_at": None},
        )

        # Preview renders the staged values; the normal URL still renders live ones.
        preview = http("GET", staged["preview_url"])
        self.assertEqual(prices(preview.text)[0], "$12")
        self.assertIn("11:30am–2:30pm", preview.text)
        self.assertIn("/book/?from=promo", preview.text)
        self.assertEqual(preview.headers.get("x-robots-tag"), "noindex")
        self.assertEqual(preview.headers.get("cache-control"), "no-store")
        self.assertRegex(preview.text, r"<meta name=['\"]robots['\"] content=['\"]noindex")
        self.assertEqual(prices(page("/lunch-menu/", staged["preview_token"]).text), ["$12"])  # [lotus_promo]
        live_home = page("/")
        self.assertEqual(prices(live_home.text)[0], "$10")
        self.assertNotIn("x-robots-tag", live_home.headers)

        # Publish with a founder approval bound to the hash.
        published = self.publish(staged)
        self.assertEqual(set(published), {"id", "status", "applied_at"})
        self.assertEqual(published["status"], "published")
        self.assertEqual(prices(page("/").text)[0], "$12")
        self.assertEqual(self.live()["promo_lunch"], "12.00")
        record = self.client.get_changeset(staged["id"]).json()
        self.assertEqual((record["status"], record["published_at"]), ("published", published["applied_at"]))
        stale_preview = http("GET", staged["preview_url"])  # the token closes once published
        self.assertNotIn("x-robots-tag", stale_preview.headers)

        # Roll back to the snapshot.
        rolled_back = self.client.rollback(staged["id"])
        self.assertEqual(rolled_back.json(), {"id": staged["id"], "status": "rolled_back"})
        self.assertEqual(prices(page("/").text)[0], "$10")
        self.assertEqual({op["key"]: self.live()[op["key"]] for op in ops}, {op["key"]: op["from"] for op in ops})
        self.assertEqual(self.client.get_changeset(staged["id"]).json()["status"], "rolled_back")

        audit = wp_state("audit", staged["id"])
        self.assertEqual(
            [(entry["action"], entry["actor"]) for entry in audit],
            [("staged", "lotus_bot"), ("publishing", "founder:founder-1"), ("published", "founder:founder-1"), ("rolled_back", "lotus_bot")],
        )

    def test_post_content_and_meta_publish_with_native_revision_and_roll_back(self):
        post = wp_state("post", 41)
        page_id = wp_state("page-id", "lunch-menu")
        meta_before = wp_state("post", page_id)["meta_desc"]
        content = paragraph('Our lunch set is now [lotus_promo type="lunch"] on weekdays.')
        meta_desc = "Weekday lunch at Lotus Kitchen, now with a longer menu."
        staged = self.stage(
            {"op": "upsert_post_blocks", "post_id": 41, "base_rev": post["latest_revision"], "content": content},
            {"op": "set_post_meta", "post_id": page_id, "key": "lotus_meta_desc", "from": meta_before, "to": meta_desc},
        )

        preview_post = page("/autumn-lunch-is-back/", staged["preview_token"]).text
        self.assertIn("Our lunch set is now <strong class=\"price\">$10</strong> on weekdays.", preview_post)
        self.assertIn(f'<meta name="description" content="{meta_desc}">', page("/lunch-menu/", staged["preview_token"]).text)
        self.assertIn("our $10 lunch set comes with a main", page("/autumn-lunch-is-back/").text)

        self.publish(staged)
        after = wp_state("post", 41)
        self.assertEqual(after["content"], content)
        self.assertGreater(after["latest_revision"], post["latest_revision"])
        self.assertEqual(wp_state("post", page_id)["meta_desc"], meta_desc)
        self.assertIn(f'<meta name="description" content="{meta_desc}">', page("/lunch-menu/").text)

        self.assertEqual(self.client.rollback(staged["id"]).status, 200)
        self.assertEqual(wp_state("post", 41)["content"], post["content"])
        self.assertEqual(wp_state("post", page_id)["meta_desc"], meta_before)

    def test_expired_or_unknown_preview_token_renders_the_live_page(self):
        staged = self.stage(self.set_op("promo_lunch", "13.00"))
        self.assertEqual(prices(http("GET", staged["preview_url"]).text)[0], "$13")
        wp_state("expire-preview", staged["id"])
        for token in (staged["preview_token"], os.urandom(32).hex(), "not-a-token"):
            with self.subTest(token=token):
                response = page("/", token)
                self.assertEqual(response.status, 200)
                self.assertEqual(prices(response.text)[0], "$10")
                self.assertNotIn("x-robots-tag", response.headers)

    def test_preview_token_is_stored_only_as_a_hash(self):
        staged = self.stage(self.set_op("hero_title", "Winter Warmers"))
        meta = wp_state("changeset-meta", staged["id"])
        self.assertNotIn(staged["preview_token"], json.dumps(meta))
        self.assertEqual(meta["_lotus_preview_hash"], hashlib.sha256(staged["preview_token"].encode()).hexdigest())

    def test_unknown_changeset_is_404(self):
        self.assertError(self.client.get_changeset("cs_000000000000"), 404, "lotus_not_found")


class RecoveryTests(LotusTestCase):
    def test_content_edit_that_keeps_the_revision_id_is_a_conflict_at_publish(self):
        post_id = wp_state("new-post", "publish")
        self.addCleanup(wp_state, "trash-post", post_id)
        staged = self.stage({"op": "upsert_post_blocks", "post_id": post_id, "base_rev": wp_state("post", post_id)["latest_revision"], "content": paragraph("Bot copy")})
        wp_state("raw-edit", post_id, paragraph("HUMAN: closed on Mondays."))

        response = self.client.publish(staged["id"], self.approve(staged))
        self.assertError(response, 409, "lotus_conflict")
        self.assertEqual(response.json()["data"]["errors"][0]["field"], "base_rev")
        self.assertIn("HUMAN", wp_state("post", post_id)["content"])

    def test_preview_expiry_ends_the_approval_window(self):
        staged = self.stage(self.set_op("hero_sub", "Seen too late"))
        wp_state("expire-preview", staged["id"])
        self.assertError(self.client.publish(staged["id"], self.approve(staged)), 409, "lotus_preview_expired")
        self.assertEqual(self.client.get_changeset(staged["id"]).json()["status"], "staged")

    def test_rollback_refuses_to_undo_a_later_change(self):
        original = self.live()["promo_brunch"]
        first = self.stage(self.set_op("promo_brunch", "15.00"))
        self.publish(first)
        second = self.stage(self.set_op("promo_brunch", "16.00"))
        self.publish(second)

        response = self.client.rollback(first["id"])
        self.assertError(response, 409, "lotus_conflict")
        self.assertEqual(self.live()["promo_brunch"], "16.00")
        self.assertEqual(self.client.rollback(second["id"]).status, 200)
        self.assertEqual(self.client.rollback(first["id"]).status, 200)
        self.assertEqual(self.live()["promo_brunch"], original)

    def test_fatal_error_during_publish_puts_the_snapshot_back(self):
        post_id = wp_state("new-post", "publish")
        self.addCleanup(wp_state, "trash-post", post_id)
        before = wp_state("post", post_id)
        brunch = self.live()["promo_brunch"]
        staged = self.stage(
            self.set_op("promo_brunch", "19.00"),
            {"op": "upsert_post_blocks", "post_id": post_id, "base_rev": before["latest_revision"], "content": paragraph("lotus-test-fatal-on-save")},
        )

        self.assertEqual(self.client.publish(staged["id"], self.approve(staged)).status, 500)
        self.assertEqual(self.client.get_changeset(staged["id"]).json()["status"], "failed")
        self.assertEqual(wp_state("post", post_id)["content"], before["content"])
        self.assertEqual(self.live()["promo_brunch"], brunch)
        last = wp_state("audit", staged["id"])[-1]
        self.assertEqual((last["action"], last["detail"]["undone"]), ("publish_failed", True))
        # The lock was released, so the next publish does not wait for it to go stale.
        started = time.monotonic()
        self.publish(self.stage(self.set_op("hero_sub", "After the crash")))
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(self.client.rollback(staged["id"]).status, 200)  # staff can still restore a failed publish


class ApprovalTests(LotusTestCase):
    def setUp(self):
        self.staged = self.stage(self.set_op("promo_brunch", "15.00"))

    def assertPublishRejected(self, token: str, code: str = "lotus_approval_invalid") -> None:
        self.assertError(self.client.publish(self.staged["id"], token), 403, code)
        self.assertEqual(self.client.get_changeset(self.staged["id"]).json()["status"], "staged")

    def test_token_signed_with_wrong_secret_is_rejected(self):
        self.assertPublishRejected(approval_token("y" * 64, self.staged["id"], self.staged["sha256"]))

    def test_alg_none_token_is_rejected(self):
        self.assertPublishRejected(self.approve(self.staged, header={"alg": "none", "typ": "JWT"}))

    def test_token_for_a_different_hash_or_changeset_is_rejected(self):
        other = self.stage(self.set_op("promo_brunch", "16.00"))
        self.assertPublishRejected(approval_token(APPROVAL_SECRET, self.staged["id"], "0" * 64))
        self.assertPublishRejected(approval_token(APPROVAL_SECRET, other["id"], other["sha256"]))

    def test_token_for_another_clients_site_is_rejected(self):
        # Multi-tenant: an approval for another site (aud) fails here even when signed with this site's key.
        self.assertPublishRejected(
            approval_token(APPROVAL_SECRET, self.staged["id"], self.staged["sha256"], aud="another-client-site")
        )

    def test_token_without_a_site_is_rejected(self):
        self.assertPublishRejected(approval_token(APPROVAL_SECRET, self.staged["id"], self.staged["sha256"], aud=None))

    def test_expired_token_is_rejected(self):
        self.assertPublishRejected(self.approve(self.staged, exp=int(time.time()) - 1))

    def test_missing_or_malformed_token_is_rejected(self):
        for token in ("", "abc", "a.b.c"):
            with self.subTest(token=token):
                self.assertPublishRejected(token)

    def test_token_cannot_be_replayed(self):
        token = self.approve(self.staged)
        self.assertEqual(self.client.publish(self.staged["id"], token).status, 200)
        self.addCleanup(self.roll_back_if_published, self.staged["id"])
        self.assertError(self.client.publish(self.staged["id"], token), 403, "lotus_approval_replay")

    def test_busy_lock_keeps_the_approval_usable(self):
        token = self.approve(self.staged)
        wp_state("hold-lock")
        self.addCleanup(wp_state, "release-lock")
        busy = self.client.publish(self.staged["id"], token)
        self.assertError(busy, 503, "lotus_busy")
        self.assertIn("retry-after", busy.headers)
        wp_state("release-lock")
        self.assertEqual(self.client.publish(self.staged["id"], token).status, 200)
        self.addCleanup(self.roll_back_if_published, self.staged["id"])

    def test_publishing_twice_is_a_bad_state(self):
        self.publish(self.staged)
        self.assertError(self.client.publish(self.staged["id"], self.approve(self.staged)), 409, "lotus_bad_state")

    def test_rollback_requires_a_published_changeset(self):
        self.assertError(self.client.rollback(self.staged["id"]), 409, "lotus_bad_state")
        self.publish(self.staged)
        self.assertEqual(self.client.rollback(self.staged["id"]).status, 200)
        self.assertError(self.client.rollback(self.staged["id"]), 409, "lotus_bad_state")

    def test_concurrent_publishes_of_one_key_apply_exactly_once(self):
        rival = self.stage(self.set_op("promo_brunch", "16.00"))
        for staged in (self.staged, rival):
            self.addCleanup(self.roll_back_if_published, staged["id"])
        with ThreadPoolExecutor(max_workers=2) as pool:  # php -S runs 4 workers, so these truly overlap
            responses = list(pool.map(lambda s: self.client.publish(s["id"], self.approve(s)), [self.staged, rival]))
        self.assertEqual(sorted(r.status for r in responses), [200, 409], [r.text for r in responses])

    def test_drift_since_staging_is_a_conflict_and_applies_nothing(self):
        title_before = self.live()["hero_title"]
        drifting = self.stage(self.set_op("hero_title", "Winter Warmers"), self.set_op("promo_brunch", "17.00"))
        self.publish(self.staged)  # promo_brunch changes under the second changeset

        response = self.client.publish(drifting["id"], self.approve(drifting))
        self.assertError(response, 409, "lotus_conflict")
        self.assertEqual([(e["op_index"], e["field"]) for e in response.json()["data"]["errors"]], [(1, "from")])
        self.assertEqual(self.live()["hero_title"], title_before)
        self.assertEqual(self.live()["promo_brunch"], "15.00")
        self.assertEqual(self.client.get_changeset(drifting["id"]).json()["status"], "staged")
        self.assertEqual(wp_state("audit", drifting["id"])[-1]["action"], "publish_conflict")


    def test_post_deleted_since_staging_is_a_conflict(self):
        post_id = wp_state("new-post")
        staged = self.stage({"op": "upsert_post_blocks", "post_id": post_id, "base_rev": 0, "content": paragraph("Hello")})
        wp_state("trash-post", post_id)

        response = self.client.publish(staged["id"], self.approve(staged))
        self.assertError(response, 409, "lotus_conflict")
        self.assertEqual(response.json()["data"]["errors"][0]["field"], "post_id")


class BotUserTests(LotusTestCase):
    def test_requests_run_as_least_privileged_bot(self):
        self.live()  # creates the bot on first use
        bot = wp_state("bot")
        self.assertEqual(bot["roles"], ["lotus_bot"])
        self.assertEqual(
            sorted(bot["role_caps"]),
            sorted(["read", "edit_posts", "edit_pages", "edit_others_posts", "edit_others_pages", "edit_published_posts", "edit_published_pages"]),
        )
        self.assertEqual({cap for cap, allowed in bot["can"].items() if allowed}, {"edit_others_posts"})
        self.assertTrue(bot["login_blocked"])

    def test_application_passwords_never_authenticate_the_bot(self):
        self.live()
        credentials = wp_state("bot-app-password")
        auth = {"Authorization": "Basic " + base64.b64encode(f"{credentials['login']}:{credentials['password']}".encode()).decode()}
        page_id = wp_state("page-id", "book")
        before = wp_state("post", page_id)["content"]
        me = http("GET", f"{WP_URL}/?rest_route=/wp/v2/users/me", headers=auth)
        self.assertEqual(me.status, 401, me.text)
        write = http("POST", f"{WP_URL}/?rest_route=/wp/v2/pages/{page_id}", json.dumps({"content": "Defaced"}).encode(), auth | {"Content-Type": "application/json"})
        self.assertEqual(write.status, 401, write.text)
        self.assertEqual(wp_state("post", page_id)["content"], before)

    def test_account_the_plugin_did_not_create_is_not_adopted(self):
        self.live()
        wp_state("foreign-bot")
        self.addCleanup(wp_state, "restore-bot")
        self.assertError(self.client.get_settings(), 503, "lotus_bot_conflict")
        self.assertEqual(wp_state("bot")["roles"], ["subscriber"])

    def test_editors_cannot_read_or_delete_changesets(self):
        staged = self.stage(self.set_op("hero_sub", "Audit me"))
        access = wp_state("editor-access", staged["id"])
        self.assertEqual(access, {"read": False, "edit": False, "delete": False, "force_deleted": False, "still_exists": True})

    def test_widened_bot_is_reset_on_next_request(self):
        wp_state("widen-bot")
        self.assertTrue(wp_state("bot")["can"]["manage_options"])
        self.live()
        self.assertEqual(wp_state("bot")["user_caps"], {"lotus_bot": True})
        self.assertFalse(wp_state("bot")["can"]["manage_options"])


if __name__ == "__main__":
    unittest.main()
