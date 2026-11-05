<?php
/**
 * One changeset, as loaded from its lotus_changeset post.
 *
 *   staged -> publishing -> published -> rolled_back
 *                       \-> failed (apply failed; the snapshot was put back)
 *
 * "publishing" is written before anything is applied, so a request that dies mid-apply leaves
 * a record that rollback can still restore from.
 */

namespace Lotus\Pipeline;

defined('ABSPATH') || exit;

final class Changeset
{
    public const STAGED = 'staged';
    public const PUBLISHING = 'publishing';
    public const PUBLISHED = 'published';
    public const FAILED = 'failed';
    public const ROLLED_BACK = 'rolled_back';

    /**
     * @param array<int, string> $base_hashes      post_id => sha256 of the post content when staged
     * @param array<int, string> $published_hashes post_id => sha256 of the post content just after publish
     */
    public function __construct(
        public int $post_id,
        public string $id,
        public string $cr_id,
        public string $sha256,
        public string $status,
        public array $ops,
        public int $created_at,
        public ?int $published_at,
        public int $preview_expires_at,
        public array $snapshot,
        public array $base_hashes,
        public array $published_hashes,
    ) {
    }

    public function preview_is_open(): bool
    {
        return $this->status === self::STAGED && time() < $this->preview_expires_at;
    }

    /** GET /changesets/{id} body. */
    public function to_response(): array
    {
        return [
            'id' => $this->id,
            'cr_id' => $this->cr_id,
            'sha256' => $this->sha256,
            'status' => $this->status,
            'ops' => $this->ops,
            'created_at' => $this->created_at,
            'published_at' => $this->published_at,
        ];
    }
}
