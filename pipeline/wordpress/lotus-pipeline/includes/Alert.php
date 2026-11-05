<?php
/**
 * Optional outbound alert to LOTUS_ALERT_WEBHOOK (defined in wp-config.php), so the orchestrator
 * can flag the event on the Trello board even if the WordPress copy of the log is erased.
 *
 * The body is JSON {event, site, at, detail}. It is signed with the pipeline secret, with a
 * prefix that keeps it distinct from request signatures:
 *   X-Lotus-Timestamp: unix seconds
 *   X-Lotus-Signature: hex HMAC-SHA256(LOTUS_PIPELINE_SECRET, "lotus-alert-v1\n" . timestamp . "\n" . hex(sha256(body)))
 */

namespace Lotus\Pipeline;

defined('ABSPATH') || exit;

final class Alert
{
    public const WEBHOOK = 'LOTUS_ALERT_WEBHOOK';
    private const TIMEOUT_SECONDS = 3;

    /** Returns true when the webhook answered 2xx; false when it is not configured or failed. */
    public static function send(string $event, array $detail): bool
    {
        $url = defined(self::WEBHOOK) ? constant(self::WEBHOOK) : null;
        $secret = Secrets::pipeline();
        if (!is_string($url) || $url === '' || $secret === null) {
            return false;
        }
        $body = (string) wp_json_encode(
            ['event' => $event, 'site' => home_url('/'), 'at' => time(), 'detail' => $detail],
            JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE
        );
        $timestamp = (string) time();
        $signature = hash_hmac('sha256', "lotus-alert-v1\n{$timestamp}\n" . hash('sha256', $body), $secret);
        // The URL comes from wp-config.php, not from a request, so plain wp_remote_post is acceptable here
        // (wp_safe_remote_post would refuse a webhook on a private network).
        $response = wp_remote_post($url, [
            'body' => $body,
            'timeout' => self::TIMEOUT_SECONDS,
            'redirection' => 0,
            'headers' => [
                'Content-Type' => 'application/json',
                'X-Lotus-Timestamp' => $timestamp,
                'X-Lotus-Signature' => $signature,
            ],
        ]);
        $code = is_wp_error($response) ? 0 : (int) wp_remote_retrieve_response_code($response);
        return $code >= 200 && $code < 300;
    }
}
