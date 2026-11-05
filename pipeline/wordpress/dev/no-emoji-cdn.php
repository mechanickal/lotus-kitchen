<?php
/**
 * Plugin Name: Lotus dev: no emoji CDN
 * Description: Local development only, installed by dev-env.sh. WordPress swaps emoji for images from s.w.org, which sandboxed environments cannot reach, so pages (and e2e screenshots) showed broken images. Browsers render the emoji natively instead.
 */

defined('ABSPATH') || exit;

remove_action('wp_head', 'print_emoji_detection_script', 7);
remove_action('wp_enqueue_scripts', 'wp_enqueue_emoji_styles');
