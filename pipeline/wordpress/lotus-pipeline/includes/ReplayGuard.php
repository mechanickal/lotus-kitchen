<?php
/**
 * Single-use identifiers: request nonces and approval-token jti claims.
 */

namespace Lotus\Pipeline;

defined('ABSPATH') || exit;

final class ReplayGuard
{
    /**
     * Records $id in $scope for $ttl seconds. Returns false if it was already recorded.
     *
     * With a persistent object cache, wp_cache_add() is an atomic add. Without one, transients
     * in wp_options leave a tiny check-then-set window; a request replayed inside it carries the
     * same signed body, and publish/rollback are serialised by Mutex, so it cannot double-apply.
     */
    public static function claim(string $scope, string $id, int $ttl): bool
    {
        $key = 'lotus_' . $scope . '_' . hash('sha256', $id);
        $ttl = max(1, $ttl);

        if (wp_using_ext_object_cache()) {
            return wp_cache_add($key, 1, 'lotus_replay', $ttl);
        }
        if (get_transient($key) !== false) {
            return false;
        }
        return set_transient($key, 1, $ttl);
    }
}
