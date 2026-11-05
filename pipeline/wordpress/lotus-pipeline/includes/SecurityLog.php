<?php
/**
 * Site-level security trail: blocked or break-glass writes to protected options, integrity
 * mismatches, and every rollback (which the integrity check cannot see).
 *
 * Stored in one non-autoloaded option, newest entries last, capped at MAX_ENTRIES. An
 * administrator or anyone with database access can still erase it, which is why every entry
 * is also sent to LOTUS_ALERT_WEBHOOK when one is configured: the copy that matters lives
 * off the WordPress host. Appends are read-modify-write, so two at the same instant can lose
 * one; the webhook copy does not.
 */

namespace Lotus\Pipeline;

defined('ABSPATH') || exit;

final class SecurityLog
{
    public const OPTION = 'lotus_security_log';
    private const MAX_ENTRIES = 200;

    public static function append(string $actor, string $action, array $detail = []): array
    {
        $entry = ['at' => time(), 'actor' => $actor, 'action' => $action, 'detail' => $detail];
        $entries = self::entries();
        $entries[] = $entry;
        update_option(self::OPTION, array_slice($entries, -self::MAX_ENTRIES), false);
        return $entry;
    }

    /** @return list<array{at: int, actor: string, action: string, detail: array}> oldest first */
    public static function entries(): array
    {
        $entries = get_option(self::OPTION, []);
        return is_array($entries) ? array_values($entries) : [];
    }

    /** "user:<id>" for a signed-in user, "unknown" otherwise (cron, CLI scripts, code running before sign-in). */
    public static function current_actor(): string
    {
        $user_id = function_exists('wp_get_current_user') ? get_current_user_id() : 0;
        return $user_id > 0 ? 'user:' . $user_id : 'unknown';
    }

    /** Where the write came from, for the audit entry. */
    public static function context(): string
    {
        return match (true) {
            wp_doing_cron() => 'cron',
            defined('WP_CLI') && WP_CLI => 'wp-cli',
            defined('REST_REQUEST') && REST_REQUEST => 'rest',
            wp_doing_ajax() => 'ajax',
            is_admin() => 'wp-admin',
            PHP_SAPI === 'cli' => 'php-cli',
            default => 'web',
        };
    }
}
