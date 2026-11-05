<?php
/**
 * Site-wide lock so only one publish or rollback runs at a time.
 *
 * The lock is a wp_options row whose value is "<acquired at>:<owner token>". Taking it is an
 * INSERT IGNORE (the unique option_name makes it atomic, as in core's WP_Upgrader::create_lock()).
 * Unlike core, a stale lock is taken over with a compare-and-swap on the value that was read,
 * so two waiters cannot both take it over, and release only deletes the caller's own row.
 */

namespace Lotus\Pipeline;

defined('ABSPATH') || exit;

final class Mutex
{
    private const PREFIX = 'lotus_lock_';

    /** @var array<string, string> lock name => the value this request holds it with */
    private static array $held = [];

    /** A lock older than $ttl seconds was left by a crashed request and may be taken over. */
    public static function acquire(string $name, int $ttl = 60): bool
    {
        global $wpdb;
        $option = self::PREFIX . $name;
        $mine = time() . ':' . bin2hex(random_bytes(8));

        $taken = (bool) $wpdb->query($wpdb->prepare(
            "INSERT IGNORE INTO {$wpdb->options} (option_name, option_value, autoload) VALUES (%s, %s, 'no')",
            $option,
            $mine
        ));
        if (!$taken) {
            $seen = $wpdb->get_var($wpdb->prepare("SELECT option_value FROM {$wpdb->options} WHERE option_name = %s", $option));
            if ($seen === null || (int) $seen > time() - $ttl) {
                return false;
            }
            $taken = 1 === (int) $wpdb->query($wpdb->prepare(
                "UPDATE {$wpdb->options} SET option_value = %s WHERE option_name = %s AND option_value = %s",
                $mine,
                $option,
                $seen
            ));
        }
        if ($taken) {
            self::$held[$name] = $mine;
        }
        return $taken;
    }

    /** Waits up to $timeout seconds for the lock. */
    public static function wait(string $name, int $timeout = 10): bool
    {
        $deadline = microtime(true) + $timeout;
        do {
            if (self::acquire($name)) {
                return true;
            }
            usleep(100_000);
        } while (microtime(true) < $deadline);
        return false;
    }

    /** Whether this request holds the lock (taken here and not released yet). */
    public static function holds(string $name): bool
    {
        return isset(self::$held[$name]);
    }

    /** Releases the lock if this request still holds it; a lock taken over meanwhile is left alone. */
    public static function release(string $name): void
    {
        global $wpdb;
        if (!isset(self::$held[$name])) {
            return;
        }
        $wpdb->query($wpdb->prepare(
            "DELETE FROM {$wpdb->options} WHERE option_name = %s AND option_value = %s",
            self::PREFIX . $name,
            self::$held[$name]
        ));
        unset(self::$held[$name]);
    }
}
