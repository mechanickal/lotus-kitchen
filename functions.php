<?php
if (!defined('ABSPATH')) { exit; }

if (!function_exists('lotus_defaults')) {
    function lotus_defaults(): array {
        return [
            'promo_lunch' => '10.00', 'promo_brunch' => '14.00',
            'hours' => 'Mon–Sun 11am–10pm', 'closure' => '',
            'address' => '1 Orchard Road, Singapore',
            'hero_title' => 'Autumn Feast', 'hero_sub' => 'Seasonal Singapore classics, cooked fresh daily.',
            'cta_label' => 'Book a table', 'cta_url' => '/book/',
        ];
    }
}
function lotus(string $key): string {
    static $s = null;
    if ($s === null) { $s = array_merge(lotus_defaults(), (array) get_option('lotus_settings_live', [])); }
    return (string) ($s[$key] ?? '');
}
function lotus_money(string $v): string {
    $f = (float) $v;
    return '$' . (floor($f) == $f ? (string) (int) $f : number_format($f, 2));
}
function lotus_cta_url(): string {
    $u = lotus('cta_url');
    return str_starts_with($u, '/') ? home_url($u) : $u;
}

add_action('after_setup_theme', function () {
    add_theme_support('title-tag');
    add_theme_support('post-thumbnails');
    add_theme_support('html5', ['search-form', 'gallery', 'caption', 'style', 'script']);
    register_nav_menu('primary', 'Primary menu');
});
add_action('wp_enqueue_scripts', function () {
    wp_enqueue_style('lotus-fonts', 'https://fonts.googleapis.com/css2?family=Fraunces:wght@500;600&family=Inter:wght@400;600&display=swap', [], null);
    wp_enqueue_style('lotus-style', get_stylesheet_uri(), [], wp_get_theme()->get('Version'));
});

// [lotus_promo type="lunch|brunch"] prints the live price, so every page stays in sync.
add_shortcode('lotus_promo', function ($atts) {
    $a = shortcode_atts(['type' => 'lunch'], $atts);
    $key = $a['type'] === 'brunch' ? 'promo_brunch' : 'promo_lunch';
    return '<strong class="price">' . esc_html(lotus_money(lotus($key))) . '</strong>';
});

// SEO: per-page meta description, writable through REST by the signed pipeline only.
foreach (['page', 'post'] as $type) {
    register_post_meta($type, 'lotus_meta_desc', [
        'type' => 'string', 'single' => true, 'show_in_rest' => true,
        'sanitize_callback' => 'sanitize_text_field',
        'auth_callback' => fn($allowed, $meta_key, $post_id) => current_user_can('edit_post', $post_id),
    ]);
}
add_action('wp_head', function () {
    if (is_singular()) {
        $d = get_post_meta(get_the_ID(), 'lotus_meta_desc', true);
        if ($d) { echo '<meta name="description" content="' . esc_attr($d) . '">' . "\n"; }
    }
});
