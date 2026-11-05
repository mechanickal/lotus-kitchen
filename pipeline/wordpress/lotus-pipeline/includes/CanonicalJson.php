<?php
/**
 * Canonical JSON, byte-identical to the orchestrator's
 *   json.dumps(x, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
 * so both sides compute the same changeset SHA-256.
 */

namespace Lotus\Pipeline;

defined('ABSPATH') || exit;

final class CanonicalJson
{
    public static function encode(mixed $value): string
    {
        return (string) wp_json_encode(self::sort_keys($value), JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE);
    }

    /** Lowercase hex SHA-256 of the canonical JSON of the ops, exactly as submitted. */
    public static function sha256(array $ops): string
    {
        return hash('sha256', self::encode($ops));
    }

    /**
     * True when PHP and Python encode the string identically: valid UTF-8 with no control
     * characters (Unicode Cc: U+0000–U+001F, U+007F–U+009F) and no U+2028/U+2029, which PHP
     * escapes even with JSON_UNESCAPED_UNICODE.
     */
    public static function is_portable_string(string $value): bool
    {
        // preg_match() returns false on invalid UTF-8, which also fails this check.
        return preg_match('/[\x{0}-\x{1F}\x{7F}-\x{9F}\x{2028}\x{2029}]/u', $value) === 0;
    }

    public static function is_list(array $value): bool
    {
        return $value === [] || array_keys($value) === range(0, count($value) - 1);
    }

    private static function sort_keys(mixed $value): mixed
    {
        if (!is_array($value)) {
            return $value;
        }
        $value = array_map([self::class, 'sort_keys'], $value);
        if (!self::is_list($value)) {
            ksort($value, SORT_STRING); // byte order, like Python's sort_keys for these keys
        }
        return $value;
    }
}
