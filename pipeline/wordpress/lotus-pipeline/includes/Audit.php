<?php
/**
 * Append-only audit trail: one post-meta row per entry on the changeset's post.
 * Rows are only ever added, never updated, so history cannot be rewritten through this API.
 */

namespace Lotus\Pipeline;

defined('ABSPATH') || exit;

final class Audit
{
    public const META_KEY = '_lotus_audit';
    public const BOT_ACTOR = 'lotus_bot';

    public static function founder(string $sub): string
    {
        return 'founder:' . $sub;
    }

    public static function append(Changeset $changeset, string $actor, string $action, array $detail = []): void
    {
        $entry = ['at' => time(), 'actor' => $actor, 'action' => $action, 'detail' => $detail];
        add_post_meta($changeset->post_id, self::META_KEY, wp_slash((string) wp_json_encode($entry)));
    }

    /** @return list<array{at: int, actor: string, action: string, detail: array}> oldest first */
    public static function entries(Changeset $changeset): array
    {
        $rows = get_post_meta($changeset->post_id, self::META_KEY, false);
        return array_map(static fn(string $row): array => json_decode($row, true), $rows);
    }
}
