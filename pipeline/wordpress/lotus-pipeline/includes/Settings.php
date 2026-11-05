<?php
/**
 * Live Tier 0 settings: theme defaults overlaid with the lotus_settings_live option,
 * the same merge the theme's lotus() helper does.
 */

namespace Lotus\Pipeline;

defined('ABSPATH') || exit;

final class Settings
{
    public const OPTION = 'lotus_settings_live';

    /** Stored overrides exactly as saved. */
    public static function stored(): array
    {
        $stored = get_option(self::OPTION, []);
        return is_array($stored) ? $stored : [];
    }

    /**
     * Current value of every catalog key. Defaults come from the theme's lotus_defaults() when
     * the theme is active, with catalog defaults behind it for any key the theme does not define.
     *
     * @return array<string, string>
     */
    public static function current(): array
    {
        $defaults = Catalog::defaults();
        if (function_exists('lotus_defaults')) {
            $defaults = array_merge($defaults, (array) lotus_defaults());
        }
        $values = array_merge($defaults, self::stored());

        $current = [];
        foreach (array_keys(Catalog::rules()) as $key) {
            $value = $values[$key] ?? '';
            $current[$key] = is_scalar($value) ? (string) $value : '';
        }
        return $current;
    }

    /**
     * The only write path for the option. SettingsGuard refuses every other writer, and lets this
     * one through only while this request holds the publish/rollback lock.
     */
    public static function save(array $stored): void
    {
        SettingsGuard::authorized(static fn() => update_option(self::OPTION, $stored));
    }

    /**
     * Drops this request's cached copy of the option. Autoloaded options are cached when the
     * request starts, so without this a publish waiting on the lock would check drift against
     * values from before the previous lock holder wrote.
     */
    public static function reload(): void
    {
        wp_cache_delete_multiple(['alloptions', 'notoptions', self::OPTION], 'options');
    }
}
