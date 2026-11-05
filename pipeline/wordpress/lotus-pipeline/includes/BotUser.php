<?php
/**
 * The lotus_bot account that signed requests run as: it can edit content, nothing more.
 */

namespace Lotus\Pipeline;

use WP_Error;
use WP_User;

defined('ABSPATH') || exit;

final class BotUser
{
    public const LOGIN = 'lotus_bot';
    public const ROLE = 'lotus_bot';

    /** No manage_options, unfiltered_html, publish_*, install_* or edit_theme_options. */
    public const CAPABILITIES = [
        'read',
        'edit_posts',
        'edit_pages',
        'edit_others_posts',
        'edit_others_pages',
        'edit_published_posts',
        'edit_published_pages',
    ];

    /** Creates the role and user on first use and resets them if anyone widened them since. */
    public static function ensure(): int|WP_Error
    {
        self::ensure_role();

        $user = get_user_by('login', self::LOGIN);
        if (!$user instanceof WP_User) {
            return wp_insert_user([
                'user_login' => self::LOGIN,
                'user_pass' => wp_generate_password(64, true, true), // never used: interactive login is blocked
                'display_name' => 'Lotus pipeline',
                'role' => self::ROLE,
            ]);
        }

        if ($user->caps !== [self::ROLE => true]) {
            $user->remove_all_caps();
            $user->set_role(self::ROLE);
        }
        return $user->ID;
    }

    /**
     * authenticate filter: the bot only ever acts through signed lotus/v1 requests, so passwords
     * and application passwords are refused for it.
     */
    public static function block_interactive_login(mixed $user): mixed
    {
        if ($user instanceof WP_User && in_array(self::ROLE, $user->roles, true)) {
            return new WP_Error('lotus_bot_login', 'This account cannot sign in.');
        }
        return $user;
    }

    private static function ensure_role(): void
    {
        $wanted = array_fill_keys(self::CAPABILITIES, true);
        $role = get_role(self::ROLE);
        if ($role !== null && $role->capabilities === $wanted) {
            return;
        }
        remove_role(self::ROLE);
        add_role(self::ROLE, 'Lotus pipeline bot', $wanted);
    }
}
