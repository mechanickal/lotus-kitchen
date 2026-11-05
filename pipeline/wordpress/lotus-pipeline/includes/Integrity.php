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
 * and alerted once per distinct tampered state, not on every run.
 */

namespace Lotus\Pipeline;

use WP_REST_Response;

defined('ABSPATH') || exit;

final class Integrity
{
    public const OPTION = 'lotus_integrity_fingerprint';
    public const CRON_HOOK = 'lotus_integrity_check';
    /** Fingerprint of the tampered state last reported, so an unchanged mismatch is reported once. */
    private const REPORTED_OPTION = 'lotus_integrity_reported';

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
     *   status is "ok", "tampered", or "no_baseline" before the first publish has recorded one.
     */
    public static function check(): array
    {
        $state = self::state();
        $actual = self::fingerprint($state);
        $record = self::raw_option(self::OPTION);
        $result = ['status' => 'ok', 'expected' => null, 'actual' => $actual, 'checked_at' => time(), 'diff_keys' => []];

        if (!is_array($record) || !isset($record['sha256'], $record['state'], $record['at'], $record['mac'])) {
            $result['status'] = 'no_baseline';
            return $result;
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

        $result['status'] = 'tampered';
        if (get_option(self::REPORTED_OPTION) !== $actual) {
            update_option(self::REPORTED_OPTION, $actual, false);
            $entry = SecurityLog::append('integrity_check', 'integrity_mismatch', $result);
            Alert::send('integrity_mismatch', $entry);
        }
        return $result;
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
