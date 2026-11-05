<?php
/**
 * Only the publish/rollback path may write the managed options.
 *
 * Settings::save() and Integrity::record() run their write inside authorized(), which works only
 * while this request holds the publish lock. Every other write (wp-admin, options.php, core's
 * /wp/v2/settings, another plugin, a leaked admin or application password) is refused and
 * audited as "blocked_direct_write":
 *
 * - update_option(): the last pre_update_option filter hands back the old value, so nothing is written.
 * - add_option() and delete_option() have no filter that can refuse them, so the row is put back
 *   the moment core reports the change (added_option / deleted_option).
 *
 * Break-glass: define('LOTUS_ALLOW_DIRECT_SETTINGS_WRITE', true) in wp-config.php lets direct
 * writes through, still audited as "direct_write_allowed". The integrity check then reports
 * the site as tampered until a signed changeset republishes it, which is intended.
 *
 * What this cannot stop: SQL that bypasses the options API, or code that removes these hooks.
 * Integrity::check() is the control for those.
 */

namespace Lotus\Pipeline;

use LogicException;

defined('ABSPATH') || exit;

final class SettingsGuard
{
    public const BREAK_GLASS = 'LOTUS_ALLOW_DIRECT_SETTINGS_WRITE';

    private static bool $authorized = false;
    /** @var array<string, object{option_value: string, autoload: string}> rows captured before a refused delete */
    private static array $deleting = [];

    /** @return list<string> */
    public static function protected_options(): array
    {
        return [Settings::OPTION, Integrity::OPTION];
    }

    public static function register(): void
    {
        add_filter('pre_update_option', [self::class, 'filter_update'], PHP_INT_MAX, 3);
        // The generic hooks, not add_option_{$option}: MySQL compares option names case-insensitively,
        // so "LOTUS_SETTINGS_LIVE" reaches the same row under a hook name nobody listens to.
        add_action('added_option', [self::class, 'revert_add'], PHP_INT_MAX, 2);
        add_action('delete_option', [self::class, 'capture_before_delete'], PHP_INT_MAX);
        add_action('deleted_option', [self::class, 'revert_delete'], PHP_INT_MAX);
        // Never offer the options to core's settings screens or /wp/v2/settings, even if a plugin registers them.
        add_filter('register_setting_args', [self::class, 'unexpose'], PHP_INT_MAX, 4);
        add_filter('allowed_options', [self::class, 'remove_from_option_pages'], PHP_INT_MAX);
    }

    /** Runs $write with protected-option writes allowed. Only valid while holding the publish lock. */
    public static function authorized(callable $write): mixed
    {
        if (!Mutex::holds(RestController::LOCK)) {
            throw new LogicException('Lotus managed options are written only while the publish lock is held.');
        }
        $previous = self::$authorized;
        self::$authorized = true;
        try {
            return $write();
        } finally {
            self::$authorized = $previous;
        }
    }

    /** pre_update_option filter, last in line so no later filter can swap the value back in. */
    public static function filter_update(mixed $value, string $option, mixed $old_value): mixed
    {
        if (self::$authorized || !self::is_protected($option) || maybe_serialize($value) === maybe_serialize($old_value)) {
            return $value;
        }
        if (self::break_glass()) {
            self::record('direct_write_allowed', $option, 'update_option', $old_value, $value);
            return $value;
        }
        self::record('blocked_direct_write', $option, 'update_option', $old_value, $value);
        return $old_value; // core sees "no change" and writes nothing
    }

    /** added_option action: the row was just inserted by someone else; remove it again. */
    public static function revert_add(string $option, mixed $value): void
    {
        if (self::$authorized || !self::is_protected($option)) {
            return;
        }
        if (self::break_glass()) {
            self::record('direct_write_allowed', $option, 'add_option', null, $value);
            return;
        }
        global $wpdb;
        $wpdb->delete($wpdb->options, ['option_name' => $option]);
        self::flush_cache($option);
        self::record('blocked_direct_write', $option, 'add_option', null, $value);
    }

    /** delete_option action (before the DELETE): keeps the row so revert_delete() can put it back. */
    public static function capture_before_delete(string $option): void
    {
        if (self::$authorized || !self::is_protected($option)) {
            return;
        }
        global $wpdb;
        $row = $wpdb->get_row($wpdb->prepare("SELECT option_value, autoload FROM {$wpdb->options} WHERE option_name = %s", $option));
        if ($row !== null) {
            self::$deleting[$option] = $row;
        }
    }

    /** deleted_option action (after a successful DELETE): restores the captured row. */
    public static function revert_delete(string $option): void
    {
        $row = self::$deleting[$option] ?? null;
        unset(self::$deleting[$option]);
        if ($row === null) {
            return;
        }
        $old_value = maybe_unserialize($row->option_value);
        if (self::break_glass()) {
            self::record('direct_write_allowed', $option, 'delete_option', $old_value, null);
            return;
        }
        global $wpdb;
        $wpdb->insert($wpdb->options, ['option_name' => $option, 'option_value' => $row->option_value, 'autoload' => $row->autoload]);
        self::flush_cache($option);
        self::record('blocked_direct_write', $option, 'delete_option', $old_value, null);
    }

    /** register_setting_args filter. */
    public static function unexpose(array $args, array $defaults, string $group, string $option): array
    {
        if (self::is_protected($option)) {
            $args['show_in_rest'] = false;
        }
        return $args;
    }

    /** allowed_options filter: options.php only saves options listed for the submitted group. */
    public static function remove_from_option_pages(array $allowed): array
    {
        foreach ($allowed as $group => $options) {
            $allowed[$group] = array_values(array_diff((array) $options, self::protected_options()));
        }
        return $allowed;
    }

    public static function break_glass(): bool
    {
        return defined(self::BREAK_GLASS) && constant(self::BREAK_GLASS) === true;
    }

    /** Case-insensitive and trimmed, as MySQL's collation and core's own trim() treat option names. */
    private static function is_protected(string $option): bool
    {
        return in_array(strtolower(trim($option)), self::protected_options(), true);
    }

    private static function record(string $action, string $option, string $via, mixed $old_value, mixed $new_value): void
    {
        $detail = [
            'option' => $option,
            'via' => $via,
            'context' => SecurityLog::context(),
            'changed_keys' => self::changed_keys($old_value, $new_value),
        ];
        $entry = SecurityLog::append(SecurityLog::current_actor(), $action, $detail);
        Alert::send($action, $entry);
    }

    /** Top-level keys whose value differs; the values themselves are public site settings but stay out of alerts. */
    private static function changed_keys(mixed $old_value, mixed $new_value): array
    {
        $old = is_array($old_value) ? $old_value : [];
        $new = is_array($new_value) ? $new_value : [];
        $keys = [];
        foreach (array_unique(array_merge(array_keys($old), array_keys($new))) as $key) {
            if (!array_key_exists($key, $old) || !array_key_exists($key, $new) || $old[$key] !== $new[$key]) {
                $keys[] = (string) $key;
            }
        }
        sort($keys);
        return $keys;
    }

    private static function flush_cache(string $option): void
    {
        wp_cache_delete_multiple(['alloptions', 'notoptions', $option], 'options');
    }
}
