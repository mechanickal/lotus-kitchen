<?php
if (!defined('ABSPATH')) { exit; }

if (!function_exists('lotus_defaults')) {
    function lotus_defaults(): array {
        return [
            'promo_lunch' => '10.00', 'promo_brunch' => '14.00',
            'promo_lunch_note' => 'Mon–Fri, 11am–2pm. Main plus drink.',
            'promo_brunch_note' => 'Sat–Sun, 10am–2pm. Shared plates.',
            'hours' => 'Mon–Sun 11am–10pm',
            'closure' => '', 'closure_until' => '',
            'address' => '1 Orchard Road, Singapore',
            'hero_title' => 'Autumn Feast', 'hero_sub' => 'Seasonal Singapore classics, cooked fresh daily.',
            'cta_label' => 'Book a table', 'cta_url' => '/book/',
        ];
    }
}

// Settings are read once per request, so a preview override must hook
// pre_option_lotus_settings_live before the first lotus() call.
function lotus(string $key): string {
    static $s = null;
    if ($s === null) { $s = array_merge(lotus_defaults(), (array) get_option('lotus_settings_live', [])); }
    $value = $s[$key] ?? '';
    return is_scalar($value) ? (string) $value : '';
}

// Formats a promo price setting: "$12" for whole dollars, "$12.50" otherwise.
// A stored value that is not a plain non-negative decimal ("abc", "-5", "")
// falls back to the theme default, so a bad write can never show "$0".
function lotus_price(string $key): string {
    foreach ([lotus($key), lotus_defaults()[$key] ?? ''] as $value) {
        if (preg_match('/^(\d+)(?:\.(\d{1,2}))?$/', trim($value), $m)) {
            $dollars = ltrim($m[1], '0') ?: '0';
            $cents = str_pad($m[2] ?? '', 2, '0');
            return '$' . ($cents === '00' ? $dollars : $dollars . '.' . $cents);
        }
    }
    return '';
}

// closure_until is the LAST day the notice shows (inclusive, site timezone).
// Empty or malformed dates mean "no expiry": a typo must never hide a closure.
function lotus_closure_active(): bool {
    if (trim(lotus('closure')) === '') { return false; }
    $until = lotus('closure_until');
    $date = DateTimeImmutable::createFromFormat('!Y-m-d', $until);
    if (!$date || $date->format('Y-m-d') !== $until) { return true; }
    return wp_date('Y-m-d') <= $until;
}

function lotus_cta_url(): string {
    $u = lotus('cta_url');
    return str_starts_with($u, '/') ? home_url($u) : $u;
}

add_action('after_setup_theme', function () {
    add_theme_support('title-tag');
    add_theme_support('post-thumbnails');
    add_theme_support('html5', ['search-form', 'gallery', 'caption', 'style', 'script']);
    register_nav_menu('primary', __('Primary menu', 'lotus-kitchen'));
});
add_action('wp_enqueue_scripts', function () {
    wp_enqueue_style('lotus-fonts', 'https://fonts.googleapis.com/css2?family=Fraunces:ital,wght@0,500;0,600;1,500&family=Inter:wght@400;600&display=swap', [], null);
    wp_enqueue_style('lotus-style', get_stylesheet_uri(), [], wp_get_theme()->get('Version'));
});

// [lotus_promo type="lunch|brunch"] prints the live price, so every page stays in sync.
add_shortcode('lotus_promo', function ($atts) {
    $a = shortcode_atts(['type' => 'lunch'], $atts);
    $key = $a['type'] === 'brunch' ? 'promo_brunch' : 'promo_lunch';
    return '<strong class="price">' . esc_html(lotus_price($key)) . '</strong>';
});

// The signed pipeline acts as a user with the lotus_bot role, which the Lotus Pipeline mu-plugin creates.
function lotus_is_pipeline_bot(int $user_id): bool {
    $user = get_userdata($user_id);
    return $user instanceof WP_User && in_array('lotus_bot', $user->roles, true);
}

// SEO: per-page meta description. Only the pipeline bot and administrators
// (manage_options) may write it; Authors and Editors cannot. edit_post is still
// required, so the bot can only change posts its role is allowed to edit.
foreach (['page', 'post'] as $type) {
    register_post_meta($type, 'lotus_meta_desc', [
        'type' => 'string', 'single' => true, 'show_in_rest' => true,
        'sanitize_callback' => 'sanitize_text_field',
        'auth_callback' => fn($allowed, $meta_key, $post_id, $user_id) =>
            (lotus_is_pipeline_bot((int) $user_id) || user_can($user_id, 'manage_options'))
            && user_can($user_id, 'edit_post', $post_id),
    ]);
}
add_action('wp_head', function () {
    if (is_singular()) {
        $d = get_post_meta(get_the_ID(), 'lotus_meta_desc', true);
        if ($d) { echo '<meta name="description" content="' . esc_attr($d) . '">' . "\n"; }
    }
});
