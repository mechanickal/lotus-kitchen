"""Integration tests for the settings lock, tamper detection and hardening, run against a real
WordPress by run.sh. Each test leaves the site as it found it.

The goal they check: managed content changes only through a signed, founder-approved changeset,
and a change made any other way is either refused or detected.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from lotus_client import http
from test_lotus_api import PIPELINE_SECRET, WP_URL, LotusTestCase, wp_state

SETTING = "hero_sub"


def wp_state_env(env: dict[str, str], command: str, *args: object) -> object:
    """wp_state() with extra wp-config constants (break-glass, alert webhook) for this one process."""
    old = {key: os.environ.get(key) for key in env}
    os.environ.update(env)
    try:
        return wp_state(command, *args)
    finally:
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class AlertListener:
    """A local webhook receiver standing in for the orchestrator's alert endpoint."""

    def __init__(self) -> None:
        received = self.received = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 (http.server API)
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                received.append(({k.lower(): v for k, v in self.headers.items()}, body))
                self.send_response(204)
                self.end_headers()

            def log_message(self, *args: object) -> None:
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/lotus-alert"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class SettingsLockTests(LotusTestCase):
    def test_admin_update_option_is_blocked_and_audited(self):
        before = wp_state("stored-settings")
        result = wp_state("admin-option", "update", SETTING, "Defaced by an admin")
        self.assertFalse(result["returned"])
        self.assertEqual(result["stored"], before)
        entry = wp_state("security-log")[-1]
        self.assertEqual(entry["action"], "blocked_direct_write")
        self.assertEqual(entry["actor"], result["user"])
        self.assertEqual(entry["detail"]["option"], "lotus_settings_live")
        self.assertEqual(entry["detail"]["via"], "update_option")
        self.assertIn(SETTING, entry["detail"]["changed_keys"])

    def test_option_name_case_does_not_bypass_the_lock(self):
        before = wp_state("stored-settings")
        result = wp_state("admin-option", "update-uppercase", SETTING, "Upper-case bypass")
        self.assertFalse(result["returned"])
        self.assertEqual(result["stored"], before)
        self.assertEqual(wp_state("security-log")[-1]["action"], "blocked_direct_write")

    def test_admin_delete_option_is_put_back_and_audited(self):
        self.publish(self.stage(self.set_op(SETTING, f"Kept {time.time_ns()}")))  # the option row exists
        before = wp_state("stored-settings")
        result = wp_state("admin-option", "delete")
        self.assertEqual(result["stored"], before)
        entry = wp_state("security-log")[-1]
        self.assertEqual((entry["action"], entry["detail"]["via"]), ("blocked_direct_write", "delete_option"))

    def test_admin_add_option_is_removed_again_and_audited(self):
        glass = {"LOTUS_TEST_BREAK_GLASS": "1"}
        before = wp_state("stored-settings") or {}
        self.addCleanup(wp_state_env, glass, "admin-option", "replace", json.dumps(before))
        wp_state_env(glass, "admin-option", "delete")  # break-glass: the row is really gone
        result = wp_state("admin-option", "add", SETTING, "Planted by add_option")
        self.assertEqual(result["stored"], [])
        entry = wp_state("security-log")[-1]
        self.assertEqual((entry["action"], entry["detail"]["via"]), ("blocked_direct_write", "add_option"))

    def test_core_rest_settings_route_cannot_change_it_even_if_a_plugin_registers_it(self):
        wp_state("expose-settings", "1")
        self.addCleanup(wp_state, "expose-settings", "0")
        credentials = wp_state("admin-app-password")
        self.addCleanup(wp_state, "revoke-admin-app-passwords")
        auth = {"Authorization": "Basic " + base64.b64encode(f"{credentials['login']}:{credentials['password']}".encode()).decode()}
        before = wp_state("stored-settings") or {}

        listed = http("GET", f"{WP_URL}/?rest_route=/wp/v2/settings", headers=auth)
        self.assertEqual(listed.status, 200, listed.text)  # the admin is authenticated
        self.assertNotIn("lotus_settings_live", listed.json())
        write = http(
            "POST", f"{WP_URL}/?rest_route=/wp/v2/settings",
            json.dumps({"lotus_settings_live": {**before, SETTING: "Defaced over REST"}}).encode(),
            auth | {"Content-Type": "application/json"},
        )
        self.assertEqual(write.status, 200, write.text)
        self.assertNotIn("lotus_settings_live", write.json())
        self.assertEqual(wp_state("stored-settings") or {}, before)

    def test_break_glass_allows_the_write_but_audits_it(self):
        before = wp_state("stored-settings")
        glass = {"LOTUS_TEST_BREAK_GLASS": "1"}
        result = wp_state_env(glass, "admin-option", "update", SETTING, "Emergency closure note")
        self.addCleanup(wp_state, "sql-put-settings", json.dumps(before))
        self.assertTrue(result["returned"])
        self.assertEqual(result["stored"][SETTING], "Emergency closure note")
        entry = wp_state("security-log")[-1]
        self.assertEqual((entry["action"], entry["actor"]), ("direct_write_allowed", result["user"]))

    def test_publish_and_rollback_still_write_through_the_lock(self):
        value = f"Signed change {time.time_ns()}"
        staged = self.stage(self.set_op(SETTING, value))
        self.publish(staged)
        self.assertEqual(self.live()[SETTING], value)
        self.assertEqual(wp_state("stored-settings")[SETTING], value)
        response = self.client.rollback(staged["id"])
        self.assertEqual(response.status, 200, response.text)
        self.assertNotEqual(self.live()[SETTING], value)


class IntegrityTests(LotusTestCase):
    def integrity(self) -> dict:
        response = self.client.request("GET", "/lotus/v1/integrity")
        self.assertEqual(response.status, 200, response.text)
        return response.json()

    def test_integrity_route_is_signed(self):
        response = self.client.request("GET", "/lotus/v1/integrity", signed=False)
        self.assertEqual(response.status, 401, response.text)

    def test_ok_after_publish_and_tampered_after_direct_sql_with_alert(self):
        self.publish(self.stage(self.set_op(SETTING, f"Baseline {time.time_ns()}")))
        clean = self.integrity()
        self.assertEqual(clean["status"], "ok", clean)
        self.assertEqual(clean["expected"], clean["actual"])
        self.assertEqual(clean["diff_keys"], [])

        stored = wp_state("stored-settings")
        self.assertTrue(wp_state("sql-put-settings", json.dumps({**stored, "promo_lunch": "0.01"})))
        self.addCleanup(wp_state, "sql-put-settings", json.dumps(stored))

        listener = AlertListener()
        self.addCleanup(listener.close)
        cron = wp_state_env({"LOTUS_TEST_ALERT_WEBHOOK": listener.url}, "integrity-check")
        self.assertTrue(cron["hooked"])
        self.assertEqual(cron["scheduled"], "hourly")
        self.assertEqual(cron["result"]["status"], "tampered")
        self.assertEqual(cron["result"]["diff_keys"], ["settings.promo_lunch"])

        self.assertEqual(len(listener.received), 1)
        headers, body = listener.received[0]
        signed = f"lotus-alert-v1\n{headers['x-lotus-timestamp']}\n{hashlib.sha256(body).hexdigest()}"
        expected = hmac.new(PIPELINE_SECRET.encode(), signed.encode(), hashlib.sha256).hexdigest()
        self.assertTrue(hmac.compare_digest(headers["x-lotus-signature"], expected))
        alert = json.loads(body)
        self.assertEqual(alert["event"], "integrity_mismatch")
        self.assertEqual(alert["detail"]["detail"]["diff_keys"], ["settings.promo_lunch"])
        self.assertEqual(wp_state("security-log")[-1]["action"], "integrity_mismatch")

        tampered = self.integrity()
        self.assertEqual(tampered["status"], "tampered")
        self.assertEqual(tampered["expected"], clean["expected"])
        self.assertNotEqual(tampered["actual"], clean["actual"])
        self.assertEqual(len(listener.received), 1, "an unchanged mismatch is reported once")

        wp_state("sql-put-settings", json.dumps(stored))
        self.assertEqual(self.integrity()["status"], "ok")

    def test_rewritten_fingerprint_without_the_secret_is_detected(self):
        self.publish(self.stage(self.set_op(SETTING, f"Baseline {time.time_ns()}")))
        stored = wp_state("stored-settings")
        wp_state("sql-put-settings", json.dumps({**stored, "promo_lunch": "0.02"}))
        self.addCleanup(wp_state, "sql-put-settings", json.dumps(stored))
        # A DB attacker recomputes the plain SHA-256 but cannot recompute the HMAC.
        forged = wp_state("sql-forge-fingerprint")
        self.addCleanup(wp_state, "sql-restore-fingerprint", json.dumps(forged["original"]))
        result = self.integrity()
        self.assertEqual(result["status"], "tampered")
        self.assertEqual(result["expected"], result["actual"])
        self.assertIn("_fingerprint", result["diff_keys"])

    def test_deleting_the_fingerprint_after_a_publish_is_tampering_not_no_baseline(self):
        # Red-team INS-01: raw SQL deletes the fingerprint row, then changes a price.
        self.publish(self.stage(self.set_op(SETTING, f"Baseline {time.time_ns()}")))
        fingerprint = wp_state("sql-option", "get", "lotus_integrity_fingerprint")
        self.assertIsInstance(fingerprint, dict)
        self.addCleanup(wp_state, "sql-option", "set", "lotus_integrity_fingerprint", json.dumps(fingerprint))
        stored = wp_state("stored-settings")
        self.assertTrue(wp_state("sql-option", "delete", "lotus_integrity_fingerprint"))
        wp_state("sql-put-settings", json.dumps({**stored, "promo_lunch": "0.03"}))
        self.addCleanup(wp_state, "sql-put-settings", json.dumps(stored))

        listener = AlertListener()
        self.addCleanup(listener.close)
        result = wp_state_env({"LOTUS_TEST_ALERT_WEBHOOK": listener.url}, "integrity-check")["result"]
        self.assertEqual(result["status"], "tampered")
        self.assertIsNone(result["expected"])
        self.assertEqual(result["diff_keys"], ["_fingerprint"])
        self.assertEqual(len(listener.received), 1)
        self.assertEqual(json.loads(listener.received[0][1])["event"], "integrity_mismatch")

    def test_a_pre_seeded_reported_marker_does_not_silence_the_alert(self):
        # Red-team INS-02: the attacker writes the plain SHA-256 of the state they are about to
        # create into the "already reported" option before tampering.
        self.publish(self.stage(self.set_op(SETTING, f"Baseline {time.time_ns()}")))
        stored = wp_state("stored-settings")
        wp_state("sql-put-settings", json.dumps({**stored, "promo_lunch": "0.04"}))
        self.addCleanup(wp_state, "sql-put-settings", json.dumps(stored))
        actual = self.integrity()["actual"]  # public: computable off-box from the documented algorithm
        wp_state("sql-option", "set", "lotus_integrity_reported", json.dumps(actual))

        listener = AlertListener()
        self.addCleanup(listener.close)
        result = wp_state_env({"LOTUS_TEST_ALERT_WEBHOOK": listener.url}, "integrity-check")["result"]
        self.assertEqual(result["status"], "tampered")
        self.assertEqual(len(listener.received), 1, "the seeded marker must not suppress the alert")
        self.assertEqual(wp_state("security-log")[-1]["action"], "integrity_mismatch")

    def test_every_rollback_is_logged_for_the_off_host_side(self):
        # Red-team OUT-1: rollback needs only the pipeline signature and re-records the
        # fingerprint, so integrity stays "ok"; the security log and alert are what show it.
        staged = self.stage(self.set_op(SETTING, f"Approved {time.time_ns()}"))
        self.publish(staged)
        response = self.client.rollback(staged["id"])
        self.assertEqual(response.status, 200, response.text)
        self.assertEqual(self.integrity()["status"], "ok")
        entry = wp_state("security-log")[-1]
        self.assertEqual(entry["action"], "rolled_back")
        self.assertEqual(entry["detail"]["changeset"], staged["id"])


class HardeningTests(LotusTestCase):
    def test_xmlrpc_answers_no_methods(self):
        call = b"<?xml version='1.0'?><methodCall><methodName>demo.sayHello</methodName><params/></methodCall>"
        response = http("POST", f"{WP_URL}/xmlrpc.php", call, {"Content-Type": "text/xml"})
        self.assertIn(b"<name>faultCode</name>", response.body)
        self.assertNotIn(b"Hello!", response.body)
        listed = http("POST", f"{WP_URL}/xmlrpc.php", call.replace(b"demo.sayHello", b"system.listMethods"), {"Content-Type": "text/xml"})
        self.assertNotIn(b"pingback.ping", listed.body)
        self.assertNotIn(b"wp.getUsersBlogs", listed.body)

    def test_no_pingback_header_on_posts_open_to_pings(self):
        post_id = wp_state("new-post", "publish")
        self.addCleanup(wp_state, "trash-post", post_id)
        response = http("GET", f"{WP_URL}/?p={post_id}")
        self.assertEqual(response.status, 200)
        self.assertNotIn("x-pingback", response.headers)

    def test_users_are_hidden_from_anonymous_rest_callers(self):
        for route in ("/wp/v2/users", "/wp/v2/users/1"):
            response = http("GET", f"{WP_URL}/?rest_route={route}")
            self.assertEqual(response.status, 401, f"{route}: {response.text}")

    def test_administrators_cannot_edit_or_install_code(self):
        caps = wp_state("file-caps")
        self.assertEqual({cap for cap, allowed in caps.items() if allowed}, {"manage_options", "edit_theme_options"})


if __name__ == "__main__":
    unittest.main()
