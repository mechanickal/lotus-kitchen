<?php
/**
 * Puts the snapshot back when a publish dies mid-apply.
 *
 * A fatal error or timeout in a save_post hook (an SEO, cache or search plugin) skips every
 * catch and finally block. Publish marks the changeset "publishing" and stores the snapshot
 * before applying anything (write-ahead), so this shutdown function can restore the snapshot,
 * mark the changeset failed and free the lock. WordPress's fatal-error handler runs first and
 * sends its 500 response without exiting, so shutdown functions registered later still run.
 */

namespace Lotus\Pipeline;

defined('ABSPATH') || exit;

final class PublishRecovery
{
    private static ?Changeset $pending = null;
    private static bool $registered = false;

    public static function arm(Changeset $changeset): void
    {
        self::$pending = $changeset;
        if (!self::$registered) {
            register_shutdown_function([self::class, 'recover']);
            self::$registered = true;
        }
    }

    public static function disarm(): void
    {
        self::$pending = null;
    }

    /** Shutdown function: does something only if the request ended between arm() and disarm(). */
    public static function recover(): void
    {
        $changeset = self::$pending;
        if ($changeset === null) {
            return;
        }
        self::$pending = null;
        $error = error_get_last();
        $undone = !is_wp_error(Ops::restore($changeset->snapshot));
        $changeset = Changesets::mark_failed($changeset);
        Audit::append($changeset, Audit::BOT_ACTOR, 'publish_failed', [
            'error' => $error['message'] ?? 'the request ended while publishing',
            'undone' => $undone,
        ]);
        CachePurge::after_change($changeset);
        Mutex::release(RestController::LOCK);
    }
}
