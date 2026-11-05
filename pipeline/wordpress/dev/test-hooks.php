<?php
/**
 * Plugin Name: Lotus dev: test hooks
 * Description: Local development only, installed by dev-env.sh. Lets the integration tests reproduce conditions real sites have: a plugin that dies in save_post, revisions turned off, and a "REST API requires login" hardening rule, and a plugin that registers the managed settings for /wp/v2/settings. Each one is off unless a test switches it on.
 */

defined('ABSPATH') || exit;

// A save_post hook that dies with a fatal error (as a broken SEO or cache plugin can), but only
// for content carrying this marker, so restoring the previous content still works.
add_action('save_post', static function (int $post_id, WP_Post $post): void {
    if (str_contains($post->post_content, 'lotus-test-fatal-on-save')) {
        trigger_error('lotus dev test hook: simulated fatal error in save_post', E_USER_ERROR);
    }
}, 10, 2);

// Revisions off for posts flagged by the tests (WP_POST_REVISIONS=false does this site-wide).
add_filter('wp_revisions_to_keep', static function (int $keep, WP_Post $post): int {
    return get_post_meta($post->ID, '_lotus_test_no_revisions', true) ? 0 : $keep;
}, 10, 2);

// The REST handbook's "require authentication for all requests" snippet, switched by an option.
add_filter('rest_authentication_errors', static function ($result) {
    if (true === $result || is_wp_error($result) || !get_option('lotus_test_require_rest_login')) {
        return $result;
    }
    return is_user_logged_in() ? $result : new WP_Error('rest_not_logged_in', 'You are not currently logged in.', ['status' => 401]);
});

// A careless plugin that registers the managed settings option for /wp/v2/settings and options.php.
add_action('init', static function (): void {
    if (get_option('lotus_test_expose_settings')) {
        register_setting('general', 'lotus_settings_live', [
            'type' => 'object',
            'show_in_rest' => ['schema' => ['type' => 'object', 'additionalProperties' => ['type' => 'string']]],
        ]);
    }
});
