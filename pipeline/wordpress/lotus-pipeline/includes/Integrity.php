<?php
/**
 * Tamper detection for what the pipeline manages: the lotus_settings_live overrides and every
 * lotus_meta_desc value.
 *
 * After each publish, failed publish and rollback, record() stores the SHA-256 of the canonical
 * JSON of that state, the state itself (to name what changed) and an HMAC over both keyed with
 * the pipeline secret, which lives in wp-config.php and not in the database. check() reads the
 * state straight from the database, bypassing the object cache and option filters, and compares.
 * It catches what PHP hooks cannot see: SQL run against the database, code that unhooks
 * SettingsGuard, break-glass writes. A database-only attacker cannot rewrite the stored
 * fingerprint to match without the secret; one who can also read wp-config.php can.
 *
 * check() runs hourly on WP-Cron and on signed GET /lotus/v1/integrity. A mismatch is logged
 * and alerted once per distinct tampered state, not on every run. The "already reported" marker
 * is itself an HMAC under the pipeline secret, so writing that option cannot silence an alert.
 *
 * A missing fingerprint only means "no baseline yet" on a site that has never published. Once
 * lotus_settings_live exists or any changeset has reached publish, the publish path always
 * recorded one, so a missing or unreadable fingerprint is reported as tampering.
 *
 * Everything here lives in the same database an attacker with SQL access can rewrite. An
 * attacker who deletes the fingerprint, the settings row and every changeset record can still
 * make the site look never-published; only a copy of the expected fingerprint held off the
 * host (not built in the reference) closes that.
 */

namespace Lotus\Pipeline;

use WP_REST_Response;

defined('ABSPATH') || exit;

final class Integrity
{
    public const OPTION = 'lotus_integrity_fingerprint';
    public const CRON_HOOK = 'lotus_integrity_check';
    /** HMAC of the tampered state last reported, so an unchanged mismatch is reported once. */
    public const REPORTED_OPTION = 'lotus_integrity_reported';

    public static function register(): void
    {
        add_action(self::CRON_HOOK, [self::class, 'run_scheduled']);
        add_action('init', [self::class, 'schedule']);
    }

    public static function schedule(): void
    {
        if (!wp_next_scheduled(self::CRON_HOOK)) {
            wp_schedule_event(time() + HOUR_IN_SECONDS, 'hourly', self::CRON_HOOK);
        }
    }

    /** WP-Cron callback. Without the secret the fingerprint cannot be verified, so it would only raise false alarms. */
    public static function run_scheduled(): void
    {
        if (Secrets::pipeline() !== null) {
            self::check();
        }
    }

    /** Stores the fingerprint of the current state. Called by Ops after it writes, under the publish lock. */
    public static function record(): void
    {
        $state = self::state();
        $record = ['sha256' => self::fingerprint($state), 'state' => $state, 'at' => time()];
        $record['mac'] = self::mac($record);
        SettingsGuard::authorized(static fn() => update_option(self::OPTION, $record, false));
    }

    /**
     * @return array{status: string, expected: ?string, actual: string, checked_at: int, diff_keys: list<string>}
     *   status is "ok", "tampered", or "no_baseline" on a site that has never published.
     */
    public static function check(): array
    {
        $state = self::state();
        $actual = self::fingerprint($state);
        $record = self::raw_option(self::OPTION);
        $result = ['status' => 'ok', 'expected' => null, 'actual' => $actual, 'checked_at' => time(), 'diff_keys' => []];

        if ($record === null && !self::has_published()) {
            $result['status'] = 'no_baseline';
            return $result;
        }
        if (!is_array($record) || !isset($record['sha256'], $record['state'], $record['at'], $record['mac'])) {
            // Deleted or overwritten: the publish path would have left a well-formed record.
            $result['diff_keys'] = ['_fingerprint'];
            return self::report_tampered($result);
        }
        $result['expected'] = (string) $record['sha256'];
        $authentic = is_string($record['mac']) && hash_equals(self::mac($record), $record['mac']);
        $result['diff_keys'] = self::diff_keys((array) $record['state'], $state);
        if (!$authentic) {
            array_unshift($result['diff_keys'], '_fingerprint');
        }
        if ($authentic && hash_equals($result['expected'], $actual)) {
            delete_option(self::REPORTED_OPTION);
            return $result;
        }

        return self::report_tampered($result);
    }

    /** Logs and alerts a mismatch, once per distinct (expected, actual) pair. */
    private static function report_tampered(array $result): array
    {
        $result['status'] = 'tampered';
        // Keyed with the secret: a plain hash of the tampered state could be pre-seeded by the attacker.
        $marker = hash_hmac('sha256', "lotus-integrity-reported-v1\n{$result['expected']}\n{$result['actual']}", (string) Secrets::pipeline());
        $reported = get_option(self::REPORTED_OPTION);
        if (!is_string($reported) || !hash_equals($marker, $reported)) {
            update_option(self::REPORTED_OPTION, $marker, false);
            $entry = SecurityLog::append('integrity_check', 'integrity_mismatch', $result);
            Alert::send('integrity_mismatch', $entry);
        }
        return $result;
    }

    /** True once the publish path has written anything, i.e. once a fingerprint must exist. */
    private static function has_published(): bool
    {
        global $wpdb;
        if (self::raw_option(Settings::OPTION) !== null) {
            return true;
        }
        return (bool) $wpdb->get_var($wpdb->prepare(
            "SELECT 1 FROM {$wpdb->postmeta} m JOIN {$wpdb->posts} p ON p.ID = m.post_id
             WHERE p.post_type = %s AND m.meta_key = %s AND m.meta_value <> %s LIMIT 1",
            Changesets::POST_TYPE,
            '_lotus_status',
            Changeset::STAGED
        ));
    }

    /** Signed GET /lotus/v1/integrity. */
    public static function rest(): WP_REST_Response
    {
        return new WP_REST_Response(self::check());
    }

    /** @return array{settings: array<string, string>, meta_desc: array<string, string>} */
    private static function state(): array
    {
        global $wpdb;
        $settings = self::raw_option(Settings::OPTION);
        $settings = is_array($settings) ? array_map(static fn($v): string => is_scalar($v) ? (string) $v : (string) wp_json_encode($v), $settings) : [];
        $meta = [];
        $rows = $wpdb->get_results($wpdb->prepare(
            "SELECT post_id, meta_value FROM {$wpdb->postmeta} WHERE meta_key = %s ORDER BY post_id, meta_id",
            Ops::META_KEY
        ));
        foreach ($rows as $row) {
            $meta[(string) $row->post_id] = (string) $row->meta_value;
        }
        return ['settings' => $settings, 'meta_desc' => $meta];
    }

    private static function fingerprint(array $state): string
    {
        return hash('sha256', CanonicalJson::encode($state));
    }

    private static function mac(array $record): string
    {
        $signed = CanonicalJson::encode(['sha256' => $record['sha256'], 'state' => $record['state'], 'at' => $record['at']]);
        return hash_hmac('sha256', "lotus-integrity-v1\n" . $signed, (string) Secrets::pipeline());
    }

    /** "settings.<key>" / "meta_desc.<post id>" entries that differ between the two states. */
    private static function diff_keys(array $expected, array $actual): array
    {
        $diff = [];
        foreach (['settings', 'meta_desc'] as $section) {
            $want = (array) ($expected[$section] ?? []);
            $have = (array) ($actual[$section] ?? []);
            foreach (array_unique(array_merge(array_keys($want), array_keys($have))) as $key) {
                if (($want[$key] ?? null) !== ($have[$key] ?? null)) {
                    $diff[] = $section . '.' . $key;
                }
            }
        }
        sort($diff);
        return $diff;
    }

    /** Reads an option row from the database itself: no object cache, no pre_option filters. */
    private static function raw_option(string $option): mixed
    {
        global $wpdb;
        $value = $wpdb->get_var($wpdb->prepare("SELECT option_value FROM {$wpdb->options} WHERE option_name = %s", $option));
        return $value === null ? null : maybe_unserialize($value);
    }
}
