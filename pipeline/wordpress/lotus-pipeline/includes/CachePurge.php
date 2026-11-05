<?php
/**
 * Tells page caches that the live site changed.
 *
 * A Tier 0 publish only updates an option, which page caches do not watch, so without a purge
 * customers keep seeing the old price until the cache expires. Known cache plugins are purged
 * directly; hosts with an edge cache or CDN hook the lotus_pipeline_applied action.
 */

namespace Lotus\Pipeline;

defined('ABSPATH') || exit;

final class CachePurge
{
    public static function after_change(Changeset $changeset): void
    {
        foreach ($changeset->ops as $op) {
            if (isset($op['post_id'])) {
                clean_post_cache($op['post_id']);
            }
        }
        // Settings render on every page, so purge whole-site caches.
        if (function_exists('rocket_clean_domain')) {
            rocket_clean_domain();           // WP Rocket
        }
        if (function_exists('w3tc_flush_all')) {
            w3tc_flush_all();                // W3 Total Cache
        }
        if (function_exists('wp_cache_clear_cache')) {
            wp_cache_clear_cache();          // WP Super Cache
        }
        do_action('litespeed_purge_all');    // LiteSpeed Cache

        /**
         * Fires after a changeset was published, failed and was undone, or rolled back.
         *
         * @param Changeset $changeset Its status says which.
         */
        do_action('lotus_pipeline_applied', $changeset);
    }
}
