<?php
/**
 * Plugin Name: Lotus Pipeline
 * Description: lotus/v1 REST API for the Lotus Kitchen theme: signed requests, validated typed changes, token previews and founder-approved, hash-bound publishing with rollback.
 * Version: 1.0.0
 * Requires at least: 6.2
 * Requires PHP: 8.0
 * License: GPL-2.0-or-later
 */

namespace Lotus\Pipeline;

defined('ABSPATH') || exit;

foreach ([
    'Catalog', 'CanonicalJson', 'Secrets', 'ReplayGuard', 'Mutex', 'BotUser', 'RequestAuth',
    'Settings', 'BlockPolicy', 'Ops', 'Changeset', 'Changesets', 'Audit', 'Approval', 'Preview', 'RestController',
] as $lotus_class) {
    require_once __DIR__ . '/includes/' . $lotus_class . '.php';
}
unset($lotus_class); // mu-plugins load in global scope

add_action('init', [Changesets::class, 'register_post_type']);
add_action('rest_api_init', [RestController::class, 'register_routes']);
add_action('template_redirect', [Preview::class, 'maybe_activate'], 0);
add_filter('authenticate', [BotUser::class, 'block_interactive_login'], 100);
