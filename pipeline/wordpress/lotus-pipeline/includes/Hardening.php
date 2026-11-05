<?php
/**
 * Small wp-admin and API hardening that narrows the ways around the pipeline. Every piece is on
 * by default and is switched off by defining its constant as false in wp-config.php:
 *
 * - LOTUS_HARDEN_XMLRPC: XML-RPC answers no methods (not even pingbacks); no X-Pingback header.
 * - LOTUS_HARDEN_USER_ENUMERATION: /wp/v2/users and the users sitemap are hidden from anonymous callers.
 * - LOTUS_HARDEN_FILE_EDITS: nobody gets edit_themes, edit_plugins, edit_files or the install,
 *   update, upload and delete capabilities for plugins and themes. Background automatic updates
 *   do not check user capabilities, so they keep working. define('DISALLOW_FILE_MODS', true) in
 *   wp-config.php is stronger (it also stops code from writing files) and is what production should
 *   use; this is the default for sites that have not set it.
 *
 * LOTUS_APPLICATION_PASSWORD_USERS (a list of user logins), when defined, is the only set of users
 * who may have application passwords. lotus_bot never may (BotUser).
 */

namespace Lotus\Pipeline;

use WP_Error;
use WP_REST_Request;
use WP_User;

defined('ABSPATH') || exit;

final class Hardening
{
    public const FILE_CAPS = [
        'edit_themes', 'edit_plugins', 'edit_files',
        'install_plugins', 'install_themes', 'upload_plugins', 'upload_themes',
        'update_plugins', 'update_themes', 'delete_plugins', 'delete_themes',
    ];
    public const APPLICATION_PASSWORD_USERS = 'LOTUS_APPLICATION_PASSWORD_USERS';

    public static function register(): void
    {
        if (self::enabled('LOTUS_HARDEN_XMLRPC')) {
            add_filter('xmlrpc_enabled', '__return_false');
            add_filter('xmlrpc_methods', static fn(): array => [], PHP_INT_MAX);
            add_filter('wp_headers', [self::class, 'drop_pingback_header'], PHP_INT_MAX);
        }
        if (self::enabled('LOTUS_HARDEN_USER_ENUMERATION')) {
            add_filter('rest_pre_dispatch', [self::class, 'hide_users_from_anonymous'], 10, 3);
            add_filter('wp_sitemaps_add_provider', static fn($provider, string $name) => $name === 'users' ? false : $provider, 10, 2);
        }
        if (self::enabled('LOTUS_HARDEN_FILE_EDITS')) {
            add_filter('map_meta_cap', [self::class, 'deny_file_changes'], PHP_INT_MAX, 2);
        }
        add_filter('wp_is_application_passwords_available_for_user', [self::class, 'application_password_allow_list'], 10, 2);
    }

    public static function drop_pingback_header(array $headers): array
    {
        unset($headers['X-Pingback']);
        return $headers;
    }

    /** rest_pre_dispatch filter. Signed pipeline requests run as lotus_bot, so they are signed in. */
    public static function hide_users_from_anonymous(mixed $result, mixed $server, WP_REST_Request $request): mixed
    {
        if ($result === null && !is_user_logged_in() && preg_match('#^/wp/v2/users(/|$)#', $request->get_route())) {
            return new WP_Error('rest_not_logged_in', 'You are not currently logged in.', ['status' => 401]);
        }
        return $result;
    }

    /** map_meta_cap filter: runs for primitive capabilities too, after core's own mapping. */
    public static function deny_file_changes(array $caps, string $cap): array
    {
        return in_array($cap, self::FILE_CAPS, true) ? ['do_not_allow'] : $caps;
    }

    public static function application_password_allow_list(bool $available, WP_User $user): bool
    {
        if (!$available || !defined(self::APPLICATION_PASSWORD_USERS)) {
            return $available;
        }
        $allowed = constant(self::APPLICATION_PASSWORD_USERS);
        $allowed = is_array($allowed) ? $allowed : array_map('trim', explode(',', (string) $allowed));
        return in_array($user->user_login, $allowed, true);
    }

    private static function enabled(string $constant): bool
    {
        return !defined($constant) || constant($constant) !== false;
    }
}
