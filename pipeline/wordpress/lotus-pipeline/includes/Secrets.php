<?php
/**
 * Shared secrets, defined as constants in wp-config.php (never stored in the database).
 */

namespace Lotus\Pipeline;

use WP_Error;

defined('ABSPATH') || exit;

final class Secrets
{
    private const MIN_LENGTH = 32;

    /** HMAC key for signed lotus/v1 requests (held by the orchestrator). */
    public static function pipeline(): ?string
    {
        return self::read('LOTUS_PIPELINE_SECRET');
    }

    /**
     * HS256 key for founder approval tokens. It must differ from the pipeline secret:
     * otherwise whoever can sign API calls could also mint approvals.
     */
    public static function approval(): ?string
    {
        $secret = self::read('LOTUS_APPROVAL_SECRET');
        return $secret !== null && $secret !== self::pipeline() ? $secret : null;
    }

    /**
     * This site's identity in a multi-site agency (LOTUS_SITE_ID in wp-config.php), or null when it
     * is not set. Approval tokens carry it as "aud". It is not a secret, just a lowercase slug.
     */
    public static function site_id(): ?string
    {
        $value = defined('LOTUS_SITE_ID') ? constant('LOTUS_SITE_ID') : null;
        return is_string($value) && preg_match('/^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/D', $value) ? $value : null;
    }

    public static function not_configured(): WP_Error
    {
        return new WP_Error('lotus_not_configured', 'The Lotus pipeline is not configured on this site.', ['status' => 503]);
    }

    /** Missing, non-string or short values count as "not configured" rather than a weak key. */
    private static function read(string $name): ?string
    {
        $value = defined($name) ? constant($name) : null;
        return is_string($value) && strlen($value) >= self::MIN_LENGTH ? $value : null;
    }
}
