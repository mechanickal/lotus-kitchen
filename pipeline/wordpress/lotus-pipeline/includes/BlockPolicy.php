<?php
/**
 * Allow-list for upsert_post_blocks content.
 *
 * Content must be serialized Gutenberg blocks of the allowed types, and each block may only
 * contain the HTML its type produces: a paragraph holds <p> with inline formatting, not a
 * <table> or a <textarea>. Links may only point at the site and the catalog's booking hosts,
 * images must be served by the site itself, class names are limited to the ones WordPress
 * writes, and the only shortcode is the theme's [lotus_promo] (a core/shortcode block holds
 * exactly one), so
 * a compromised orchestrator cannot place phishing links, trackers, hidden text or another
 * plugin's shortcode on a live page. kses still runs on publish (lotus_bot has no
 * unfiltered_html) as a second layer. The orchestrator's validate_markup() applies the same rules.
 */

namespace Lotus\Pipeline;

use WP_HTML_Tag_Processor;

defined('ABSPATH') || exit;

final class BlockPolicy
{
    /** Allowed blocks and the tags each may contain itself (inner blocks are checked on their own). */
    public const ALLOWED_TAGS = [
        'core/heading' => ['H2', 'H3', 'H4', 'A', 'STRONG', 'EM', 'BR'],
        'core/paragraph' => ['P', 'A', 'STRONG', 'EM', 'BR'],
        'core/list' => ['UL', 'OL'],
        'core/list-item' => ['LI', 'A', 'STRONG', 'EM', 'BR'],
        'core/quote' => ['BLOCKQUOTE', 'P', 'CITE', 'BR'],
        'core/image' => ['FIGURE', 'IMG', 'FIGCAPTION', 'A'],
        'core/shortcode' => [],
        'core/separator' => ['HR'],
    ];

    /** The one shortcode content may use: the theme's live promo price. */
    public const SHORTCODE = '/^\[lotus_promo type="(lunch|brunch)"\]$/D';
    public const SHORTCODE_REASON = 'the only shortcode allowed is [lotus_promo type="lunch"] or [lotus_promo type="brunch"]';

    /** Block attributes that turn into inline CSS, classes or ids when the block renders. */
    private const FORBIDDEN_BLOCK_ATTRIBUTES = ['style', 'className', 'anchor'];

    /** Class names WordPress writes into block markup; anything else could hide or restyle content. */
    private const CLASS_NAME = '/^(wp-|has-|size-|align)[a-z0-9-]*$/D';

    /** Attributes that hold a URL. */
    private const URL_ATTRIBUTES = ['href', 'src', 'srcset', 'cite', 'action', 'formaction', 'poster', 'xlink:href'];

    /** @return string[] Reasons the content is not allowed (empty when it is). */
    public static function violations(string $content): array
    {
        $blocks = parse_blocks($content);
        $named = array_filter($blocks, static fn(array $block): bool => $block['blockName'] !== null);
        if ($named === []) {
            return ['must contain at least one block'];
        }

        $violations = [];
        foreach ($blocks as $block) {
            self::check_block($block, $violations);
        }
        return array_values(array_unique($violations));
    }

    /** @param string[] $violations */
    private static function check_block(array $block, array &$violations): void
    {
        $name = $block['blockName'];
        if ($name === null) {
            // parse_blocks() reports text between blocks as a nameless "freeform" block.
            if (trim($block['innerHTML']) !== '') {
                $violations[] = 'HTML outside blocks (classic/freeform content) is not allowed';
            }
            return;
        }
        if (!isset(self::ALLOWED_TAGS[$name])) {
            $violations[] = "block {$name} is not allowed";
            return;
        }
        foreach (self::FORBIDDEN_BLOCK_ATTRIBUTES as $attribute) {
            if (array_key_exists($attribute, $block['attrs'])) {
                $violations[] = "block attribute \"{$attribute}\" is not allowed";
            }
        }

        $html = implode('', array_filter($block['innerContent'], 'is_string'));
        if ($name === 'core/shortcode' && !preg_match(self::SHORTCODE, trim($html))) {
            $violations[] = self::SHORTCODE_REASON;
        }
        // Shortcodes run plugin code (forms, embeds, account pages), so only the theme's own may render.
        preg_match_all('/' . get_shortcode_regex() . '/', $html, $shortcodes);
        foreach ($shortcodes[0] as $shortcode) {
            if (!preg_match(self::SHORTCODE, $shortcode)) {
                $violations[] = self::SHORTCODE_REASON;
            }
        }
        self::check_html($name, $html, $violations);

        foreach ($block['innerBlocks'] as $inner) {
            self::check_block($inner, $violations);
        }
    }

    /** @param string[] $violations */
    private static function check_html(string $block_name, string $html, array &$violations): void
    {
        $tags = new WP_HTML_Tag_Processor($html);
        while ($tags->next_tag()) {
            $tag = $tags->get_tag();
            if (!in_array($tag, self::ALLOWED_TAGS[$block_name], true)) {
                $violations[] = '<' . strtolower($tag) . "> is not allowed in {$block_name}";
            }
            foreach ($tags->get_attribute_names_with_prefix('') ?? [] as $attribute) {
                $value = $tags->get_attribute($attribute);
                if (str_starts_with($attribute, 'on')) {
                    $violations[] = "event handler attribute {$attribute} is not allowed";
                } elseif ($attribute === 'style') {
                    $violations[] = 'style attributes are not allowed';
                } elseif ($attribute === 'class' && is_string($value)) {
                    foreach (preg_split('/\s+/', trim($value), -1, PREG_SPLIT_NO_EMPTY) as $class) {
                        if (!preg_match(self::CLASS_NAME, $class)) {
                            $violations[] = "class \"{$class}\" is not allowed";
                        }
                    }
                } elseif (in_array($attribute, self::URL_ATTRIBUTES, true) && is_string($value)) {
                    $reason = self::url_violation($attribute, $value);
                    if ($reason !== null) {
                        $violations[] = $reason;
                    }
                }
            }
        }
    }

    /** Links: the site or the catalog's URL hosts. Everything else (images, srcset): the site only. */
    private static function url_violation(string $attribute, string $value): ?string
    {
        $urls = $attribute === 'srcset'
            ? array_map(static fn(string $candidate): string => (string) strtok(trim($candidate), ' '), explode(',', $value))
            : [$value];
        $is_link = in_array($attribute, ['href', 'cite'], true);
        $hosts = [(string) wp_parse_url(home_url(), PHP_URL_HOST)];
        if ($is_link) {
            $hosts = array_merge($hosts, Catalog::rules()['cta_url']['allowed_hosts']);
        }

        foreach ($urls as $url) {
            if (wp_kses_bad_protocol($url, wp_allowed_protocols()) !== $url) {
                return "{$attribute} must use an allowed URL protocol (no javascript: or data:)";
            }
            if (!self::url_allowed($url, $hosts)) {
                return $is_link
                    ? "{$attribute} must link to this site or " . implode(', ', array_slice($hosts, 1))
                    : "{$attribute} must be an image served by this site";
            }
        }
        return null;
    }

    /** A site-relative path (never "//host"), or an http(s) URL on one of $hosts or their subdomains. */
    private static function url_allowed(string $url, array $hosts): bool
    {
        if (preg_match('/[\s\\\\]/', $url)) {
            return false; // browsers read "/\evil.example" as "//evil.example"
        }
        if (str_starts_with($url, '/')) {
            return !str_starts_with($url, '//');
        }
        $parts = wp_parse_url($url);
        if (!is_array($parts) || !in_array($parts['scheme'] ?? '', ['http', 'https'], true) || empty($parts['host']) || isset($parts['user'])) {
            return false;
        }
        $host = strtolower($parts['host']);
        foreach ($hosts as $allowed) {
            if ($host === $allowed || str_ends_with($host, '.' . $allowed)) {
                return true;
            }
        }
        return false;
    }
}
