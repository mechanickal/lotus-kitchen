<?php
/**
 * Test helper: reads state the API deliberately does not expose (audit trail, stored token
 * hash, the bot's capabilities) straight from WordPress, and sets up a few test scenarios.
 *
 *   php wp_state.php <site-dir> <command> [arg] [arg2]
 *
 * Commands: audit <cs_id> | autosave <post_id> | changeset-meta <cs_id> | expire-preview <cs_id>
 *           page-id <slug> | post <post_id> | new-post [status] | trash-post <post_id> | bot | widen-bot
 *           bot-app-password | foreign-bot | restore-bot | editor-access <cs_id>
 *           lock-post <post_id> | unlock-post <post_id> | flag-post <post_id> <flag> | raw-edit <post_id> <content>
 *           hold-lock | release-lock | require-rest-login <0|1>
 */

use Lotus\Pipeline\Audit;
use Lotus\Pipeline\BotUser;
use Lotus\Pipeline\Changesets;
use Lotus\Pipeline\Ops;
use Lotus\Pipeline\RestController;

if (PHP_SAPI !== 'cli' || $argc < 3) {
    fwrite(STDERR, "usage: php wp_state.php <site-dir> <command> [arg]\n");
    exit(2);
}
[, $site_dir, $command] = $argv;
$arg = $argv[3] ?? '';
$arg2 = $argv[4] ?? '';

$_SERVER['HTTP_HOST'] = 'localhost';
require $site_dir . '/wp-load.php';

$changeset = static function (string $id) {
    $found = Changesets::find($id);
    if ($found === null) {
        fwrite(STDERR, "no changeset $id\n");
        exit(1);
    }
    return $found;
};

$bot = static fn() => get_user_by('login', BotUser::LOGIN);
$admin_id = static fn(): int => (int) get_users(['role' => 'administrator', 'number' => 1, 'fields' => 'ID'])[0];
$editor = static function (): WP_User {
    $user = get_user_by('login', 'lotus_test_editor');
    return $user ?: get_user_by('id', wp_insert_user(['user_login' => 'lotus_test_editor', 'user_pass' => wp_generate_password(32), 'role' => 'editor']));
};
$checked_caps = ['manage_options', 'unfiltered_html', 'publish_posts', 'publish_pages', 'install_plugins', 'edit_theme_options', 'edit_users', 'edit_others_posts'];

$result = match ($command) {
    'audit' => Audit::entries($changeset($arg)),
    // What the block editor saves while someone is mid-edit: a revision named <id>-autosave-v1.
    'autosave' => _wp_put_post_revision(get_post((int) $arg, ARRAY_A), true),
    'changeset-meta' => array_map(static fn(array $values) => $values[0], get_post_meta($changeset($arg)->post_id)),
    'expire-preview' => update_post_meta($changeset($arg)->post_id, '_lotus_preview_expires_at', time() - 1),
    'page-id' => get_page_by_path($arg)?->ID,
    'post' => [
        'content' => get_post_field('post_content', (int) $arg, 'raw'),
        'meta_desc' => get_post_meta((int) $arg, Ops::META_KEY, true),
        'latest_revision' => Ops::latest_revision_id((int) $arg),
    ],
    'new-post' => wp_insert_post(['post_title' => 'Scratch post', 'post_status' => $arg ?: 'draft', 'post_content' => '<!-- wp:paragraph --><p>Draft</p><!-- /wp:paragraph -->']),
    'trash-post' => (bool) wp_trash_post((int) $arg),
    'bot' => [
        'roles' => $bot()->roles,
        'user_caps' => $bot()->caps,
        'role_caps' => array_keys(array_filter(get_role(BotUser::ROLE)->capabilities)),
        'can' => array_combine($checked_caps, array_map(static fn(string $cap): bool => user_can($bot(), $cap), $checked_caps)),
        // A WP_User passed into "authenticate" skips the password checks, so only our filter can refuse it.
        'login_blocked' => is_wp_error(apply_filters('authenticate', $bot(), BotUser::LOGIN, '')),
    ],
    'widen-bot' => $bot()->add_cap('manage_options'),
    // An application password an admin might have created for the bot (v2 of the spec suggested one).
    'bot-app-password' => ['login' => BotUser::LOGIN, 'password' => WP_Application_Passwords::create_new_application_password($bot()->ID, ['name' => 'lotus test'])[0]],
    // Turns the bot into an account the plugin did not create (a pre-registered "lotus_bot").
    'foreign-bot' => (static function () use ($bot): bool {
        $bot()->set_role('subscriber');
        return delete_option(BotUser::ID_OPTION);
    })(),
    'restore-bot' => (static function () use ($bot): bool {
        $bot()->set_role(BotUser::ROLE);
        return update_option(BotUser::ID_OPTION, $bot()->ID, false);
    })(),
    'editor-access' => (static function () use ($changeset, $editor, $arg): array {
        $post_id = $changeset($arg)->post_id;
        $user = $editor();
        return [
            'read' => user_can($user, 'read_post', $post_id),
            'edit' => user_can($user, 'edit_post', $post_id),
            'delete' => user_can($user, 'delete_post', $post_id),
            'force_deleted' => (bool) wp_delete_post($post_id, true),
            'still_exists' => Changesets::find($arg) !== null,
        ];
    })(),
    // What the block editor does while an admin has the post open.
    'lock-post' => (static function () use ($admin_id, $arg) {
        require_once ABSPATH . 'wp-admin/includes/post.php';
        wp_set_current_user($admin_id());
        return wp_set_post_lock((int) $arg);
    })(),
    'unlock-post' => delete_post_meta((int) $arg, '_edit_lock'),
    'flag-post' => update_post_meta((int) $arg, '_lotus_test_' . $arg2, 1),
    // A content change that leaves the latest revision ID as it was (revisions off, or an autosave updated in place).
    'raw-edit' => (static function () use ($arg, $arg2): bool {
        global $wpdb;
        $updated = (bool) $wpdb->update($wpdb->posts, ['post_content' => $arg2], ['ID' => (int) $arg]);
        clean_post_cache((int) $arg);
        return $updated;
    })(),
    'hold-lock' => add_option('lotus_lock_' . RestController::LOCK, time() . ':held-by-test', '', false),
    'release-lock' => delete_option('lotus_lock_' . RestController::LOCK),
    'require-rest-login' => update_option('lotus_test_require_rest_login', $arg === '1' ? 1 : 0),
};

echo wp_json_encode($result, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE), "\n";
