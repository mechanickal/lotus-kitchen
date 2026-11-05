<?php
/**
 * Allow-list for upsert_post_blocks content.
 *
 * Content must be serialized Gutenberg blocks of the allowed types only, with no markup that
 * can run script or restyle the page. kses still runs on publish (lotus_bot has no
 * unfiltered_html) as a second layer; this policy rejects bad content up front with a reason,
 * so what the founder approved is what gets stored. It is at least as strict as the
 * orchestrator's validate_markup() on every rule the two share.
 */

namespace Lotus\Pipeline;

use WP_HTML_Tag_Processor;

defined('ABSPATH') || exit;

final class BlockPolicy
{
    public const ALLOWED_BLOCKS = [
        'core/heading',
        'core/paragraph',
        'core/list',
        'core/list-item',
        'core/quote',
        'core/image',
        'core/shortcode',
        'core/separator',
    ];

    /** Attributes that hold a URL; their protocol must be one WordPress allows (no javascript:, data:, ...). */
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
        if (!in_array($name, self::ALLOWED_BLOCKS, true)) {
            $violations[] = "block {$name} is not allowed";
            return;
        }
        // Block supports turn a "style" block attribute into inline CSS when the block renders.
        if (array_key_exists('style', $block['attrs'])) {
            $violations[] = "block attribute \"style\" is not allowed";
        }

        self::check_html(implode('', array_filter($block['innerContent'], 'is_string')), $violations);
        foreach ($block['innerBlocks'] as $inner) {
            self::check_block($inner, $violations);
        }
    }

    /** @param string[] $violations */
    private static function check_html(string $html, array &$violations): void
    {
        $tags = new WP_HTML_Tag_Processor($html);
        while ($tags->next_tag()) {
            if (in_array($tags->get_tag(), ['SCRIPT', 'STYLE'], true)) {
                $violations[] = '<' . strtolower($tags->get_tag()) . '> is not allowed';
            }
            foreach ($tags->get_attribute_names_with_prefix('') ?? [] as $attribute) {
                if (str_starts_with($attribute, 'on')) {
                    $violations[] = "event handler attribute {$attribute} is not allowed";
                } elseif ($attribute === 'style') {
                    $violations[] = 'style attributes are not allowed';
                } elseif (in_array($attribute, self::URL_ATTRIBUTES, true) && !self::is_safe_url($tags->get_attribute($attribute))) {
                    $violations[] = "{$attribute} must use an allowed URL protocol (no javascript: or data:)";
                }
            }
        }
    }

    /** True when kses would keep the (entity-decoded) URL as it is, i.e. its protocol is allowed. */
    private static function is_safe_url(string|bool|null $url): bool
    {
        return !is_string($url) || wp_kses_bad_protocol($url, wp_allowed_protocols()) === $url;
    }
}
