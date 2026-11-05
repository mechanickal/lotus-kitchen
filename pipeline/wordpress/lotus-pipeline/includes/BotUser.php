<?php
/**
 * The lotus_bot account that signed requests run as: it can edit content, nothing more.
 *
 * The bot only ever acts through signed lotus/v1 requests. Password logins, auth cookies and
 * application passwords never resolve to it, and an existing account that this plugin did not
 * create is never adopted, so nobody can pre-register "lotus_bot" to inherit its rights.
 */

namespace Lotus\Pipeline;

use WP_Application_Passwords;
use WP_Error;
use WP_Session_Tokens;
use WP_User;

defined('ABSPATH') || exit;

final class BotUser
{
    public const LOGIN = 'lotus_bot';
    public const ROLE = 'lotus_bot';
    /** ID of the account this plugin created; the login alone proves nothing. */
    public const ID_OPTION = 'lotus_bot_user_id';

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
            $id = wp_insert_user([
                'user_login' => self::LOGIN,
                'user_pass' => wp_generate_password(64, true, true), // never used: every login path is refused
                'display_name' => 'Lotus pipeline',
                'role' => self::ROLE,
            ]);
            if (!is_wp_error($id)) {
                update_option(self::ID_OPTION, $id, false);
            }
            return $id;
        }

        $stored_id = (int) get_option(self::ID_OPTION, 0);
        // Accounts created before the ID was recorded carry the role only this plugin assigns.
        $legacy = $stored_id === 0 && $user->roles === [self::ROLE];
        if ($user->ID !== $stored_id && !$legacy) {
            return new WP_Error(
                'lotus_bot_conflict',
                'A user named lotus_bot exists that the Lotus pipeline did not create; rename or delete it.',
                ['status' => 503]
            );
        }
        if ($legacy) {
            update_option(self::ID_OPTION, $user->ID, false);
        }
        if ($legacy || $user->caps !== [self::ROLE => true]) {
            $user->remove_all_caps();
            $user->set_role(self::ROLE);
            self::revoke_credentials($user->ID);
        }
        return $user->ID;
    }

    /** authenticate filter: refuses username/password and XML-RPC logins for the bot. */
    public static function block_interactive_login(mixed $user): mixed
    {
        if ($user instanceof WP_User && self::is_bot($user)) {
            return new WP_Error('lotus_bot_login', 'This account cannot sign in.');
        }
        return $user;
    }

    /**
     * determine_current_user filter (after core's cookie and application-password handlers):
     * a session that resolves to the bot counts as anonymous. Signed requests set the bot as
     * the current user directly (RequestAuth), so they never pass through here.
     */
    public static function refuse_session(mixed $user_id): mixed
    {
        if (is_int($user_id) && $user_id > 0) {
            $user = get_userdata($user_id);
            if ($user instanceof WP_User && self::is_bot($user)) {
                return false;
            }
        }
        return $user_id;
    }

    /** wp_is_application_passwords_available_for_user filter: never for the bot. */
    public static function refuse_application_passwords(bool $available, WP_User $user): bool
    {
        return $available && !self::is_bot($user);
    }

    private static function is_bot(WP_User $user): bool
    {
        return $user->ID === (int) get_option(self::ID_OPTION, 0) || in_array(self::ROLE, $user->roles, true);
    }

    /** Ends every login session and deletes application passwords the account may have collected. */
    private static function revoke_credentials(int $user_id): void
    {
        WP_Session_Tokens::get_instance($user_id)->destroy_all();
        WP_Application_Passwords::delete_all_application_passwords($user_id);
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
