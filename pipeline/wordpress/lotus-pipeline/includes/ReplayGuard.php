<?php
/**
 * Single-use identifiers: request nonces and approval-token jti claims.
 *
 * Each claim is a row in wp_options whose unique option_name makes INSERT IGNORE atomic, so
 * two concurrent requests with the same nonce cannot both win. Object caches are not used:
 * Redis or Memcached may evict a key early, and APCu is not shared between web servers.
 */

namespace Lotus\Pipeline;

defined('ABSPATH') || exit;

final class ReplayGuard
{
    private const PREFIX = 'lotus_seen_';
    private const PURGE_ONE_IN = 50;

    /** Records $id in $scope for $ttl seconds. Returns false if it is already recorded. */
    public static function claim(string $scope, string $id, int $ttl): bool
    {
        global $wpdb;
        $name = self::option_name($scope, $id);
        $now = time();
        $expires = self::stamp($now + max(1, $ttl));

        $inserted = $wpdb->query($wpdb->prepare(
            "INSERT IGNORE INTO {$wpdb->options} (option_name, option_value, autoload) VALUES (%s, %s, 'no')",
            $name,
            $expires
        ));
        if ($inserted) {
            if (random_int(1, self::PURGE_ONE_IN) === 1) {
                self::purge_expired($now);
            }
            return true;
        }
        // Recorded before: an expired record may be reused, by exactly one request (compare-and-swap).
        $seen = self::expiry($name);
        if ($seen === null || $seen >= self::stamp($now)) {
            return false;
        }
        return 1 === (int) $wpdb->query($wpdb->prepare(
            "UPDATE {$wpdb->options} SET option_value = %s WHERE option_name = %s AND option_value = %s",
            $expires,
            $name,
            $seen
        ));
    }

    /** True while $id is recorded in $scope (read-only, claims nothing). */
    public static function seen(string $scope, string $id): bool
    {
        $expires = self::expiry(self::option_name($scope, $id));
        return $expires !== null && $expires >= self::stamp(time());
    }

    private static function expiry(string $name): ?string
    {
        global $wpdb;
        $value = $wpdb->get_var($wpdb->prepare("SELECT option_value FROM {$wpdb->options} WHERE option_name = %s", $name));
        return $value === null ? null : (string) $value;
    }

    private static function purge_expired(int $now): void
    {
        global $wpdb;
        $wpdb->query($wpdb->prepare(
            "DELETE FROM {$wpdb->options} WHERE option_name LIKE %s AND option_value < %s",
            $wpdb->esc_like(self::PREFIX) . '%',
            self::stamp($now)
        ));
    }

    private static function option_name(string $scope, string $id): string
    {
        return self::PREFIX . $scope . '_' . substr(hash('sha256', $id), 0, 40);
    }

    /** Zero-padded so expiry times compare correctly as strings on MySQL and SQLite alike. */
    private static function stamp(int $time): string
    {
        return sprintf('%012d', $time);
    }
}
