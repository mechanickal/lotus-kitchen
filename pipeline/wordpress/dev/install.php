<?php
/**
 * Installs and seeds the local Lotus Kitchen site (called by dev-env.sh).
 *
 *   php install.php <site-dir> <admin-password>
 *
 * Uses WordPress's own installer API, so the dev environment does not need wp-cli.
 */

if (PHP_SAPI !== 'cli' || $argc !== 3) {
    fwrite(STDERR, "usage: php install.php <site-dir> <admin-password>\n");
    exit(2);
}
[, $site_dir, $admin_password] = $argv;

define('WP_INSTALLING', true);
$_SERVER['HTTP_HOST'] = 'localhost'; // read by core during bootstrap, even from the CLI
require $site_dir . '/wp-load.php';
require_once ABSPATH . 'wp-admin/includes/upgrade.php';

add_filter('pre_wp_mail', '__return_true'); // skip the "new site" email

if (is_blog_installed()) {
    fwrite(STDERR, "WordPress is already installed in $site_dir\n");
    exit(1);
}

wp_install('Lotus Kitchen', 'admin', 'admin@example.test', false, '', $admin_password);
switch_theme('lotus-kitchen');
update_option('timezone_string', 'Asia/Singapore');
update_option('blogdescription', 'Seasonal Singapore classics');
$GLOBALS['wp_rewrite']->set_permalink_structure('/%postname%/');
flush_rewrite_rules(false);

// The same posts as the orchestrator's fake site (seed_posts() in
// pipeline/orchestrator/src/lotus_pipeline/fake_wp.py): same IDs, slugs, titles, content and
// meta descriptions, so golden fixtures that cite post IDs replay unchanged against this real
// WordPress. pipeline/e2e/run_e2e.sh checks that the two stay in sync.
$lotus_paragraph = static fn(string $text): string => "<!-- wp:paragraph --><p>$text</p><!-- /wp:paragraph -->";
$lotus_promo = static fn(string $type): string => "<!-- wp:shortcode -->[lotus_promo type=\"$type\"]<!-- /wp:shortcode -->";
$lotus_posts = [
    [7, 'page', 'lunch-menu', 'Lunch Menu',
        $lotus_paragraph('Hawker favourites, refined. Our weekday lunch menu pairs a main with a drink.') . $lotus_promo('lunch'),
        'Weekday lunch at Lotus Kitchen on Orchard Road: hawker favourites, refined.'],
    [8, 'page', 'weekend-brunch', 'Weekend Brunch',
        $lotus_paragraph('Slow mornings, big tables. Our weekend brunch menu is made for sharing.') . $lotus_promo('brunch'),
        'Weekend brunch at Lotus Kitchen: shared plates and slow mornings.'],
    [9, 'page', 'desserts', 'Desserts', $lotus_paragraph('Our dessert menu: mochi, tiramisu, lava cake.'), ''],
    [10, 'page', 'book', 'Book a Table', $lotus_paragraph('Book a table at Lotus Kitchen on Orchard Road.'), ''],
    // Post #41 is the "old blog post that hard-codes $10" from the architecture walkthrough.
    [41, 'post', 'autumn-lunch-is-back', 'Autumn Lunch Is Back',
        $lotus_paragraph('Autumn lunch is back at Lotus Kitchen: our $10 lunch set comes with a main and a kopi.'), ''],
];

// WordPress's own sample content would otherwise show up in the nav, the journal list and search results.
foreach (['post' => 'hello-world', 'page' => 'sample-page'] as $type => $slug) {
    $sample = get_page_by_path($slug, OBJECT, $type);
    if ($sample) {
        wp_delete_post($sample->ID, true);
    }
}

foreach ($lotus_posts as [$id, $type, $slug, $title, $content, $meta_desc]) {
    $post_id = wp_insert_post(
        ['import_id' => $id, 'post_type' => $type, 'post_status' => 'publish', 'post_name' => $slug, 'post_title' => $title, 'post_content' => $content],
        true
    );
    if (is_wp_error($post_id) || $post_id !== $id) {
        // import_id is silently ignored when the ID is taken, which would break the fixtures.
        fwrite(STDERR, "could not create /$slug/ as #$id: " . (is_wp_error($post_id) ? $post_id->get_error_message() : "got #$post_id") . "\n");
        exit(1);
    }
    if ($meta_desc !== '') {
        update_post_meta($post_id, 'lotus_meta_desc', $meta_desc);
    }
    echo "$type /$slug/ => $post_id\n";
}
