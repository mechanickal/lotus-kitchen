<?php
/**
 * Test helper: reads state the API deliberately does not expose (audit trail, stored token
 * hash, the bot's capabilities) straight from WordPress, and sets up a few test scenarios.
 *
 *   php wp_state.php <site-dir> <command> [arg]
 *
 * Commands: audit <cs_id> | autosave <post_id> | changeset-meta <cs_id> | expire-preview <cs_id>
 *           page-id <slug> | post <post_id> | new-post [status] | trash-post <post_id> | bot | widen-bot
 */

use Lotus\Pipeline\Audit;
use Lotus\Pipeline\BotUser;
use Lotus\Pipeline\Changesets;
use Lotus\Pipeline\Ops;

if (PHP_SAPI !== 'cli' || $argc < 3) {
    fwrite(STDERR, "usage: php wp_state.php <site-dir> <command> [arg]\n");
    exit(2);
}
[, $site_dir, $command] = $argv;
$arg = $argv[3] ?? '';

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
};

echo wp_json_encode($result, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE), "\n";
