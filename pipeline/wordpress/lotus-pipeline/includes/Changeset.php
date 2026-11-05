<?php
/**
 * One staged / published / rolled-back changeset, as loaded from its lotus_changeset post.
 */

namespace Lotus\Pipeline;

defined('ABSPATH') || exit;

final class Changeset
{
    public const STAGED = 'staged';
    public const PUBLISHED = 'published';
    public const ROLLED_BACK = 'rolled_back';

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
