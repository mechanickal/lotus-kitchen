<?php
/**
 * Founder preview: any front-end URL with ?lotus_preview=<token> renders the staged changeset
 * on the live site, through the same code paths that will render it once published.
 *
 * Invalid, expired or already-published tokens are ignored and the page renders normally,
 * so the response never says whether a token exists.
 */

namespace Lotus\Pipeline;

defined('ABSPATH') || exit;

final class Preview
{
    public const QUERY_VAR = 'lotus_preview';

    /** template_redirect: runs before the theme renders and before its first lotus() call. */
    public static function maybe_activate(): void
    {
        // No WordPress nonce here: the 256-bit token itself is the credential.
        $token = isset($_GET[self::QUERY_VAR]) ? wp_unslash($_GET[self::QUERY_VAR]) : null;
        if (!is_string($token) || !preg_match('/^[0-9a-f]{64}$/D', $token)) {
            return;
        }
        $changeset = Changesets::find_by_preview_token($token);
        if ($changeset === null || !$changeset->preview_is_open()) {
            return;
        }

        // Page-cache plugins honour DONOTCACHEPAGE and nocache_headers(), CDNs honour no-store.
        if (!defined('DONOTCACHEPAGE')) {
            define('DONOTCACHEPAGE', true);
        }
        nocache_headers();
        header('X-Robots-Tag: noindex');
        header('Cache-Control: no-store');
        header('Referrer-Policy: no-referrer'); // the URL carries the token
        add_filter('wp_robots', 'wp_robots_no_robots');

        self::stage_settings($changeset->ops);
        self::stage_meta($changeset->ops);
        self::stage_content($changeset->ops);
    }

    private static function stage_settings(array $ops): void
    {
        $staged = [];
        foreach ($ops as $op) {
            if ($op['op'] === 'set_setting') {
                $staged[$op['key']] = $op['to'];
            }
        }
        if ($staged === []) {
            return;
        }
        // Merged once, before the filter exists, so the filter never calls get_option() on itself.
        $merged = array_merge(Settings::stored(), $staged);
        add_filter('pre_option_' . Settings::OPTION, static fn(): array => $merged);
    }

    private static function stage_meta(array $ops): void
    {
        $staged = [];
        foreach ($ops as $op) {
            if ($op['op'] === 'set_post_meta') {
                $staged[$op['post_id']] = $op['to'];
            }
        }
        if ($staged === []) {
            return;
        }
        add_filter(
            'get_post_metadata',
            static function ($value, $post_id, $meta_key) use ($staged) {
                return $meta_key === Ops::META_KEY && isset($staged[(int) $post_id]) ? [$staged[(int) $post_id]] : $value;
            },
            10,
            3
        );
    }

    private static function stage_content(array $ops): void
    {
        $staged = [];
        foreach ($ops as $op) {
            if ($op['op'] === 'upsert_post_blocks') {
                // Publishing saves through kses as lotus_bot, so the preview shows the same filtered markup.
                $staged[$op['post_id']] = wp_kses_post($op['content']);
            }
        }
        if ($staged === []) {
            return;
        }
        // Priority 1: swap the source before do_blocks (9), wpautop and shortcodes run on it.
        add_filter(
            'the_content',
            static function ($content) use ($staged) {
                $post_id = get_the_ID();
                return $post_id !== false && isset($staged[$post_id]) ? $staged[$post_id] : $content;
            },
            1
        );
    }
}
