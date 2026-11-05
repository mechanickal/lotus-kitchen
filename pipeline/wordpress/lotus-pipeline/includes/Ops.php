<?php
/**
 * The v1 op vocabulary: validation, drift detection, and snapshot / apply / restore.
 *
 *   set_setting         {op, key, from, to}
 *   set_post_meta       {op, post_id, key: "lotus_meta_desc", from, to}
 *   upsert_post_blocks  {op, post_id, base_rev, content}
 */

namespace Lotus\Pipeline;

use WP_Error;
use WP_Post;

defined('ABSPATH') || exit;

final class Ops
{
    public const MAX_OPS = 20;
    public const META_KEY = 'lotus_meta_desc';
    public const META_MAX_LENGTH = 155;
    private const POST_TYPES = ['post', 'page'];

    /** Exact fields of each op and their JSON types: anything else is rejected. */
    private const SHAPES = [
        'set_setting' => ['op' => 'string', 'key' => 'string', 'from' => 'string', 'to' => 'string'],
        'set_post_meta' => ['op' => 'string', 'post_id' => 'int', 'key' => 'string', 'from' => 'string', 'to' => 'string'],
        'upsert_post_blocks' => ['op' => 'string', 'post_id' => 'int', 'base_rev' => 'int', 'content' => 'string'],
    ];

    /**
     * Checks shapes and values. Must run as lotus_bot: edit rights are checked with current_user_can().
     *
     * @return list<array{op_index: int, field: string, reason: string}>
     */
    public static function validate(array $ops): array
    {
        $errors = [];
        foreach ($ops as $index => $op) {
            foreach (self::validate_op($op) as [$field, $reason]) {
                $errors[] = ['op_index' => $index, 'field' => $field, 'reason' => $reason];
            }
        }
        return $errors;
    }

    /**
     * Compares each op's "from" / base_rev with the live site (optimistic concurrency). A target
     * post that was deleted, became uneditable or is open in the editor is a conflict too, and so
     * is post content that changed since staging ($base_hashes): a revision ID alone misses edits
     * when revisions are off or when an autosave is updated in place.
     *
     * @param array<int, string> $base_hashes post_id => content hash recorded at staging
     * @return list<array{op_index: int, field: string, reason: string}>
     */
    public static function conflicts(array $ops, array $base_hashes = []): array
    {
        $settings = Settings::current();
        $conflicts = [];
        foreach ($ops as $index => $op) {
            $post = isset($op['post_id']) ? self::editable_post($op['post_id']) : null;
            $reason = is_string($post) ? $post : ($post instanceof WP_Post ? self::lock_holder($post) : null);
            if ($reason !== null) {
                $conflicts[] = ['op_index' => $index, 'field' => 'post_id', 'reason' => $reason];
                continue;
            }
            [$field, $live] = match ($op['op']) {
                'set_setting' => ['from', $settings[$op['key']]],
                'set_post_meta' => ['from', (string) get_post_meta($op['post_id'], $op['key'], true)],
                'upsert_post_blocks' => ['base_rev', self::latest_revision_id($op['post_id'])],
            };
            if ($op[$field] !== $live) {
                $conflicts[] = ['op_index' => $index, 'field' => $field, 'reason' => 'changed on the site since planning; live value is ' . wp_json_encode($live)];
            } elseif ($op['op'] === 'upsert_post_blocks' && isset($base_hashes[$op['post_id']]) && $base_hashes[$op['post_id']] !== self::content_hash($op['post_id'])) {
                $conflicts[] = ['op_index' => $index, 'field' => 'base_rev', 'reason' => 'the post content changed on the site since staging'];
            }
        }
        return $conflicts;
    }

    /**
     * Before a rollback: every target must still hold what this changeset published, otherwise
     * restoring the snapshot would silently undo a later change (another changeset or a human edit).
     *
     * @param array<int, string> $published_hashes post_id => content hash recorded right after publish
     * @return list<array{op_index: int, field: string, reason: string}>
     */
    public static function rollback_conflicts(array $ops, array $published_hashes): array
    {
        $settings = Settings::current();
        $conflicts = [];
        foreach ($ops as $index => $op) {
            $changed = match ($op['op']) {
                'set_setting' => $settings[$op['key']] !== $op['to'],
                'set_post_meta' => (string) get_post_meta($op['post_id'], $op['key'], true) !== $op['to'],
                'upsert_post_blocks' => ($published_hashes[$op['post_id']] ?? null) !== self::content_hash($op['post_id']),
            };
            if ($changed) {
                $field = $op['op'] === 'upsert_post_blocks' ? 'content' : 'to';
                $conflicts[] = ['op_index' => $index, 'field' => $field, 'reason' => 'changed on the site since this changeset was published'];
            }
        }
        return $conflicts;
    }

    /** @return array<int, string> post_id => content hash, for every post an upsert_post_blocks op targets */
    public static function content_hashes(array $ops): array
    {
        $hashes = [];
        foreach ($ops as $op) {
            if ($op['op'] === 'upsert_post_blocks') {
                $hashes[$op['post_id']] = self::content_hash($op['post_id']);
            }
        }
        return $hashes;
    }

    /** Captures what each op will overwrite, so restore() can undo it exactly. */
    public static function snapshot(array $ops): array
    {
        $stored = Settings::stored();
        return array_map(
            static fn(array $op): array => match ($op['op']) {
                'set_setting' => [
                    'op' => 'set_setting',
                    'key' => $op['key'],
                    'existed' => array_key_exists($op['key'], $stored),
                    'value' => $stored[$op['key']] ?? null,
                ],
                'set_post_meta' => [
                    'op' => 'set_post_meta',
                    'post_id' => $op['post_id'],
                    'key' => $op['key'],
                    'existed' => metadata_exists('post', $op['post_id'], $op['key']),
                    'value' => get_post_meta($op['post_id'], $op['key'], true),
                ],
                'upsert_post_blocks' => [
                    'op' => 'upsert_post_blocks',
                    'post_id' => $op['post_id'],
                    'content' => get_post_field('post_content', $op['post_id'], 'raw'),
                ],
            },
            $ops
        );
    }

    /**
     * Applies validated ops. Post content goes through wp_update_post(), so WordPress keeps a
     * native revision and runs kses for lotus_bot exactly as the preview did.
     */
    public static function apply(array $ops): bool|WP_Error
    {
        $stored = Settings::stored();
        foreach ($ops as $op) {
            switch ($op['op']) {
                case 'set_setting':
                    $stored[$op['key']] = $op['to'];
                    break;
                case 'set_post_meta':
                    update_post_meta($op['post_id'], $op['key'], wp_slash($op['to']));
                    break;
                case 'upsert_post_blocks':
                    $result = wp_update_post(wp_slash(['ID' => $op['post_id'], 'post_content' => $op['content']]), true);
                    if (is_wp_error($result)) {
                        return $result;
                    }
                    break;
            }
        }
        Settings::save($stored);
        Integrity::record();
        return true;
    }

    /**
     * Puts back everything snapshot() captured, newest op first. A failing post update does not
     * stop the rest from being restored; the first error is returned at the end.
     */
    public static function restore(array $snapshot): bool|WP_Error
    {
        $stored = Settings::stored();
        $first_error = null;
        // These are bytes that were already stored before publish, so lotus_bot's kses
        // filter must not rewrite them (an admin may have saved markup the bot could not).
        kses_remove_filters();
        try {
            foreach (array_reverse($snapshot) as $entry) {
                switch ($entry['op']) {
                    case 'set_setting':
                        if ($entry['existed']) {
                            $stored[$entry['key']] = $entry['value'];
                        } else {
                            unset($stored[$entry['key']]);
                        }
                        break;
                    case 'set_post_meta':
                        if ($entry['existed']) {
                            update_post_meta($entry['post_id'], $entry['key'], wp_slash($entry['value']));
                        } else {
                            delete_post_meta($entry['post_id'], $entry['key']);
                        }
                        break;
                    case 'upsert_post_blocks':
                        $result = wp_update_post(wp_slash(['ID' => $entry['post_id'], 'post_content' => $entry['content']]), true);
                        if (is_wp_error($result) && $first_error === null) {
                            $first_error = $result;
                        }
                        break;
                }
            }
        } finally {
            kses_init();
        }
        Settings::save($stored);
        Integrity::record();
        return $first_error ?? true;
    }

    /**
     * base_rev: the newest revision ID, 0 when there is none. This is the number core REST
     * publishes as _links.predecessor-version, which is how the orchestrator reads base_rev
     * without credentials, so both sides must use core's definition (autosaves included).
     */
    public static function latest_revision_id(int $post_id): int
    {
        $latest = wp_get_latest_revision_id_and_total_count($post_id);
        return is_wp_error($latest) ? 0 : (int) $latest['latest_id'];
    }

    private static function content_hash(int $post_id): string
    {
        clean_post_cache($post_id); // another request may have saved it since this one started
        return hash('sha256', (string) get_post_field('post_content', $post_id, 'raw'));
    }

    /** Why the post may not be written now: someone has it open in the editor (core's post lock). */
    private static function lock_holder(WP_Post $post): ?string
    {
        require_once ABSPATH . 'wp-admin/includes/post.php'; // wp_check_post_lock() is admin-only
        return wp_check_post_lock($post->ID) === false ? null : 'is open in the editor by another user';
    }

    /** @return list<array{0: string, 1: string}> [field, reason] pairs */
    private static function validate_op(mixed $op): array
    {
        if (!is_array($op) || CanonicalJson::is_list($op)) {
            return [['op', 'must be an object']];
        }
        $shape = is_string($op['op'] ?? null) ? (self::SHAPES[$op['op']] ?? null) : null;
        if ($shape === null) {
            return [['op', 'must be one of ' . implode(', ', array_keys(self::SHAPES))]];
        }

        $errors = [];
        foreach (array_keys(array_diff_key($op, $shape)) as $field) {
            $errors[] = [(string) $field, 'is not a field of ' . $op['op']];
        }
        foreach ($shape as $field => $type) {
            $value = $op[$field] ?? null;
            if (!array_key_exists($field, $op)) {
                $errors[] = [$field, 'is required'];
            } elseif ($type === 'int' && !is_int($value)) {
                $errors[] = [$field, 'must be an integer'];
            } elseif ($type === 'string' && !is_string($value)) {
                $errors[] = [$field, 'must be a string'];
            } elseif ($type === 'string' && !CanonicalJson::is_portable_string($value)) {
                $errors[] = [$field, 'must be UTF-8 without control characters, U+2028 or U+2029'];
            }
        }
        if ($errors !== []) {
            return $errors;
        }

        return match ($op['op']) {
            'set_setting' => self::validate_setting($op),
            'set_post_meta' => self::validate_post_meta($op),
            'upsert_post_blocks' => self::validate_post_blocks($op),
        };
    }

    private static function validate_setting(array $op): array
    {
        if (!Catalog::has($op['key'])) {
            return [['key', 'is not a setting in the catalog']];
        }
        $reason = Catalog::violation($op['key'], $op['to']);
        return $reason === null ? [] : [['to', $reason]];
    }

    private static function validate_post_meta(array $op): array
    {
        if ($op['key'] !== self::META_KEY) {
            return [['key', 'must be ' . self::META_KEY]];
        }
        $post = self::editable_post($op['post_id']);
        if (!$post instanceof WP_Post) {
            return [['post_id', $post]];
        }
        if (!current_user_can('edit_post_meta', $post->ID, self::META_KEY)) {
            return [['post_id', 'lotus_bot may not edit ' . self::META_KEY . ' on this post']];
        }

        $to = $op['to'];
        if (mb_strlen($to, 'UTF-8') > self::META_MAX_LENGTH) {
            return [['to', 'must be at most ' . self::META_MAX_LENGTH . ' characters']];
        }
        // The registered sanitizer runs on save; anything it would change would make the
        // stored text differ from the text the founder approved.
        if (strpbrk($to, '<>') !== false || sanitize_meta(self::META_KEY, $to, 'post', $post->post_type) !== $to) {
            return [['to', 'must be plain text that WordPress stores unchanged (no HTML, no leading, trailing or repeated spaces)']];
        }
        return [];
    }

    private static function validate_post_blocks(array $op): array
    {
        $errors = [];
        $post = self::editable_post($op['post_id']);
        if (!$post instanceof WP_Post) {
            $errors[] = ['post_id', $post];
        }
        if ($op['base_rev'] < 0) {
            $errors[] = ['base_rev', 'must be 0 or a revision ID'];
        } elseif ($post instanceof WP_Post && !wp_revisions_enabled($post)) {
            // base_rev would always be 0, so edits made after planning could not be detected.
            $errors[] = ['base_rev', 'revisions are disabled for this post, so concurrent edits cannot be detected'];
        }
        foreach (BlockPolicy::violations($op['content']) as $reason) {
            $errors[] = ['content', $reason];
        }
        return $errors;
    }

    /** The post, or the reason it cannot be edited. */
    private static function editable_post(int $post_id): WP_Post|string
    {
        $post = $post_id > 0 ? get_post($post_id) : null;
        if (!$post instanceof WP_Post || !in_array($post->post_type, self::POST_TYPES, true) || $post->post_status === 'trash') {
            return 'is not an existing post or page';
        }
        if (!current_user_can('edit_post', $post->ID)) {
            return 'is not editable by lotus_bot';
        }
        return $post;
    }
}
