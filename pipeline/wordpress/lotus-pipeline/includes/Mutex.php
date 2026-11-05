<?php
/**
 * Site-wide lock so only one publish or rollback runs at a time.
 */

namespace Lotus\Pipeline;

defined('ABSPATH') || exit;

final class Mutex
{
    private const PREFIX = 'lotus_lock_';

    /**
     * Takes the lock with an INSERT IGNORE on wp_options: the unique option_name makes it atomic.
     * This is the technique core uses in WP_Upgrader::create_lock(). A lock older than $ttl
     * seconds was left by a crashed request and is taken over.
     */
    public static function acquire(string $name, int $ttl = 60): bool
    {
        if (self::insert($name)) {
            return true;
        }
        global $wpdb;
        $locked_at = (int) $wpdb->get_var($wpdb->prepare(
            "SELECT option_value FROM {$wpdb->options} WHERE option_name = %s",
            self::PREFIX . $name
        ));
        if ($locked_at > time() - $ttl) {
            return false;
        }
        self::release($name);
        return self::insert($name);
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

    public static function release(string $name): void
    {
        global $wpdb;
        $wpdb->delete($wpdb->options, ['option_name' => self::PREFIX . $name]);
    }

    private static function insert(string $name): bool
    {
        global $wpdb;
        return (bool) $wpdb->query($wpdb->prepare(
            "INSERT IGNORE INTO {$wpdb->options} (option_name, option_value, autoload) VALUES (%s, %s, 'no')",
            self::PREFIX . $name,
            (string) time()
        ));
    }
}
