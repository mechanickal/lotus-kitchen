<?php
/**
 * Storage for changesets: a non-public "lotus_changeset" post type with protected meta.
 */

namespace Lotus\Pipeline;

use WP_Error;
use WP_Post;

defined('ABSPATH') || exit;

final class Changesets
{
    public const POST_TYPE = 'lotus_changeset';
    public const PREVIEW_TTL = DAY_IN_SECONDS;

    // Underscore-prefixed meta is "protected": hidden from custom-field UIs and core REST.
    private const META = [
        'cr_id' => '_lotus_cr_id',
        'sha256' => '_lotus_sha256',
        'status' => '_lotus_status',
        'ops' => '_lotus_ops',
        'created_at' => '_lotus_created_at',
        'published_at' => '_lotus_published_at',
        'preview_hash' => '_lotus_preview_hash',
        'preview_expires_at' => '_lotus_preview_expires_at',
        'snapshot' => '_lotus_snapshot',
    ];

    public static function register_post_type(): void
    {
        register_post_type(self::POST_TYPE, [
            'label' => 'Lotus changesets',
            'public' => false,
            'show_ui' => false,
            'show_in_rest' => false,
            'query_var' => false,
            'rewrite' => false,
            'can_export' => false,
            'supports' => ['title'],
        ]);
    }

    /**
     * Stores a validated changeset as staged.
     *
     * @return array{0: Changeset, 1: string}|WP_Error The changeset and its preview token. Only
     *                                                  the token's SHA-256 is stored.
     */
    public static function create(string $cr_id, array $ops, string $sha256): array|WP_Error
    {
        do {
            $id = 'cs_' . bin2hex(random_bytes(6));
        } while (self::find($id) !== null);

        $post_id = wp_insert_post(
            ['post_type' => self::POST_TYPE, 'post_status' => 'private', 'post_title' => $id, 'post_name' => $id],
            true
        );
        if (is_wp_error($post_id)) {
            return $post_id;
        }

        $token = bin2hex(random_bytes(32));
        $now = time();
        self::write($post_id, [
            'cr_id' => $cr_id,
            'sha256' => $sha256,
            'status' => Changeset::STAGED,
            'ops' => wp_json_encode($ops),
            'created_at' => $now,
            'preview_hash' => hash('sha256', $token),
            'preview_expires_at' => $now + self::PREVIEW_TTL,
        ]);
        return [self::load(get_post($post_id)), $token];
    }

    public static function find(string $id): ?Changeset
    {
        $posts = get_posts([
            'post_type' => self::POST_TYPE,
            'post_status' => 'private',
            'name' => $id,
            'numberposts' => 1,
        ]);
        return $posts ? self::load($posts[0]) : null;
    }

    public static function find_by_preview_token(string $token): ?Changeset
    {
        $posts = get_posts([
            'post_type' => self::POST_TYPE,
            'post_status' => 'private',
            'meta_key' => self::META['preview_hash'],
            'meta_value' => hash('sha256', $token),
            'numberposts' => 1,
        ]);
        return $posts ? self::load($posts[0]) : null;
    }

    public static function mark_published(Changeset $changeset, array $snapshot): Changeset
    {
        self::write($changeset->post_id, [
            'status' => Changeset::PUBLISHED,
            'published_at' => time(),
            'snapshot' => wp_json_encode($snapshot),
        ]);
        return self::load(get_post($changeset->post_id));
    }

    public static function mark_rolled_back(Changeset $changeset): Changeset
    {
        self::write($changeset->post_id, ['status' => Changeset::ROLLED_BACK]);
        return self::load(get_post($changeset->post_id));
    }

    /** Re-reads a changeset, e.g. after taking the publish lock. */
    public static function refresh(Changeset $changeset): Changeset
    {
        clean_post_cache($changeset->post_id);
        return self::load(get_post($changeset->post_id));
    }

    private static function write(int $post_id, array $fields): void
    {
        foreach ($fields as $field => $value) {
            update_post_meta($post_id, self::META[$field], wp_slash((string) $value));
        }
    }

    private static function load(WP_Post $post): Changeset
    {
        $meta = static fn(string $field): string => (string) get_post_meta($post->ID, self::META[$field], true);
        $published_at = $meta('published_at');

        return new Changeset(
            post_id: $post->ID,
            id: $post->post_name,
            cr_id: $meta('cr_id'),
            sha256: $meta('sha256'),
            status: $meta('status'),
            ops: json_decode($meta('ops'), true) ?? [],
            created_at: (int) $meta('created_at'),
            published_at: $published_at === '' ? null : (int) $published_at,
            preview_expires_at: (int) $meta('preview_expires_at'),
            snapshot: json_decode($meta('snapshot') ?: '[]', true) ?? [],
        );
    }
}
