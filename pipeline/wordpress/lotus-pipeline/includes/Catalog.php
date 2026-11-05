<?php
/**
 * Tier 0 settings schema: the server-side copy of
 * docs/ai-agency/rag/lotus-kitchen/settings-catalog.json.
 *
 * The orchestrator validates against the JSON file and this class validates again on the
 * site (defence in depth). tests/catalog_parity_test.php fails if the two drift apart.
 * Pure PHP (no WordPress calls) so that test can load it on its own.
 */

namespace Lotus\Pipeline;

defined('ABSPATH') || exit;

final class Catalog
{
    public const SCHEMA_VERSION = '1.1.0';

    /** Rules per key. Field names match the JSON catalog; "allowed_hosts" comes from cta_url's "allowed" text. */
    private const SETTINGS = [
        'promo_lunch' => ['type' => 'decimal', 'format' => '^\d{1,3}\.\d{2}$', 'min' => 1, 'max' => 200, 'default' => '10.00'],
        'promo_brunch' => ['type' => 'decimal', 'format' => '^\d{1,3}\.\d{2}$', 'min' => 1, 'max' => 200, 'default' => '14.00'],
        'hours' => ['type' => 'string', 'max_length' => 80, 'default' => 'Mon–Sun 11am–10pm'],
        'closure' => ['type' => 'string', 'max_length' => 140, 'allow_empty' => true, 'default' => ''],
        'closure_until' => ['type' => 'date', 'format' => 'YYYY-MM-DD', 'allow_empty' => true, 'default' => ''],
        'address' => ['type' => 'string', 'max_length' => 120, 'default' => '1 Orchard Road, Singapore'],
        'hero_title' => ['type' => 'string', 'max_length' => 40, 'default' => 'Autumn Feast'],
        'hero_sub' => ['type' => 'string', 'max_length' => 120, 'default' => 'Seasonal Singapore classics, cooked fresh daily.'],
        'cta_label' => ['type' => 'string', 'max_length' => 24, 'default' => 'Book a table'],
        'cta_url' => ['type' => 'url', 'allowed_hosts' => ['lotuskitchen.sg', 'wa.me', 'chope.co'], 'default' => '/book/'],
        'promo_lunch_note' => ['type' => 'string', 'max_length' => 60, 'default' => 'Mon–Fri, 11am–2pm. Main plus drink.'],
        'promo_brunch_note' => ['type' => 'string', 'max_length' => 60, 'default' => 'Sat–Sun, 10am–2pm. Shared plates.'],
    ];

    /** @return array<string, array<string, mixed>> */
    public static function rules(): array
    {
        return self::SETTINGS;
    }

    public static function has(string $key): bool
    {
        return isset(self::SETTINGS[$key]);
    }

    /** @return array<string, string> */
    public static function defaults(): array
    {
        return array_map(static fn(array $rule): string => $rule['default'], self::SETTINGS);
    }

    /** Returns why $value is not acceptable for $key, or null when it is valid. */
    public static function violation(string $key, string $value): ?string
    {
        $rule = self::SETTINGS[$key];
        if ($value === '' && !empty($rule['allow_empty'])) {
            return null;
        }

        switch ($rule['type']) {
            case 'decimal':
                // "D": without it, "$" also matches before a trailing newline.
                if (!preg_match('~' . $rule['format'] . '~D', $value)) {
                    return 'must be a price like 12.50';
                }
                $cents = (int) str_replace('.', '', $value);
                if ($cents < $rule['min'] * 100 || $cents > $rule['max'] * 100) {
                    return sprintf('must be between %d.00 and %d.00', $rule['min'], $rule['max']);
                }
                return null;

            case 'string':
                if (trim($value) === '') {
                    return 'must not be empty';
                }
                if (mb_strlen($value, 'UTF-8') > $rule['max_length']) {
                    return sprintf('must be at most %d characters', $rule['max_length']);
                }
                if (strpbrk($value, '<>') !== false) {
                    return 'must be plain text (no HTML)';
                }
                return null;

            case 'date':
                if (!preg_match('/^(\d{4})-(\d{2})-(\d{2})$/D', $value, $m) || !checkdate((int) $m[2], (int) $m[3], (int) $m[1])) {
                    return 'must be a real date in YYYY-MM-DD format';
                }
                return null;

            case 'url':
                return self::url_violation($value, $rule['allowed_hosts']);
        }

        return 'has an unsupported type';
    }

    /**
     * A site-relative path ("/book/", never "//host"), or an https:// URL on an allow-listed host
     * or one of its subdomains. Backslashes are refused because browsers read "/\evil.com" as "//evil.com".
     *
     * @param string[] $allowed_hosts
     */
    private static function url_violation(string $url, array $allowed_hosts): ?string
    {
        if ($url === '' || preg_match('/[\s\\\\]/', $url)) {
            return 'must be a URL without spaces or backslashes';
        }
        if (str_starts_with($url, '/')) {
            return str_starts_with($url, '//') ? 'must not be protocol-relative (//host)' : null;
        }
        if (!str_starts_with($url, 'https://')) {
            return 'must be a site path starting with / or an https:// URL';
        }

        $parts = parse_url($url);
        if (!is_array($parts) || empty($parts['host']) || isset($parts['user']) || isset($parts['pass'])) {
            return 'must be a well-formed https:// URL';
        }
        $host = strtolower($parts['host']);
        foreach ($allowed_hosts as $allowed) {
            if ($host === $allowed || str_ends_with($host, '.' . $allowed)) {
                return null;
            }
        }
        return 'host is not on the allow-list (' . implode(', ', $allowed_hosts) . ')';
    }
}
