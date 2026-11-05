<?php
/**
 * Plugin Name: Lotus Pipeline
 * Description: lotus/v1 REST API for the Lotus Kitchen theme: signed requests, validated typed changes, token previews and founder-approved, hash-bound publishing with rollback. Managed settings can only be written by that publish path, and an hourly integrity check detects changes made around it.
 * Version: 1.0.0
 * Requires at least: 6.2
 * Requires PHP: 8.0
 * License: GPL-2.0-or-later
 */

namespace Lotus\Pipeline;

defined('ABSPATH') || exit;

foreach ([
    'Catalog', 'CanonicalJson', 'Secrets', 'ReplayGuard', 'Mutex', 'BotUser', 'RequestAuth', 'Settings',
    'BlockPolicy', 'Ops', 'Changeset', 'Changesets', 'Audit', 'Approval', 'CachePurge', 'PublishRecovery',
    'Preview', 'RestController', 'SecurityLog', 'Alert', 'SettingsGuard', 'Integrity', 'Hardening',
] as $lotus_class) {
    require_once __DIR__ . '/includes/' . $lotus_class . '.php';
}
unset($lotus_class); // mu-plugins load in global scope

add_action('init', [Changesets::class, 'register_post_type']);
add_filter('pre_delete_post', [Changesets::class, 'refuse_deletion'], 10, 2);
add_filter('pre_trash_post', [Changesets::class, 'refuse_deletion'], 10, 2);
add_action('rest_api_init', [RestController::class, 'register_routes']);
// Before other authentication handlers, so "REST requires login" rules see the signed bot.
add_filter('rest_authentication_errors', [RequestAuth::class, 'authenticate'], 1);
add_action('template_redirect', [Preview::class, 'maybe_activate'], 0);

// The bot never signs in: passwords, XML-RPC, auth cookies and application passwords are refused.
add_filter('authenticate', [BotUser::class, 'block_interactive_login'], 100);
add_filter('determine_current_user', [BotUser::class, 'refuse_session'], 99);
add_filter('wp_is_application_passwords_available_for_user', [BotUser::class, 'refuse_application_passwords'], 10, 2);

// Managed settings change only through publish/rollback; anything else is refused and audited.
SettingsGuard::register();
// Detects what hooks cannot stop (direct SQL, unhooked guards): hourly and on GET /lotus/v1/integrity.
Integrity::register();
// XML-RPC off, no anonymous user enumeration, no plugin/theme file edits; each switchable in wp-config.php.
Hardening::register();
