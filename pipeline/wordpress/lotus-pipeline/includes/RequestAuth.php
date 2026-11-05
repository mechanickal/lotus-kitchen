<?php
/**
 * HMAC request signing for lotus/v1 (the permission_callback of every signed route).
 *
 *   canonical = METHOD \n ROUTE \n TIMESTAMP \n NONCE \n hex(sha256(raw body))
 *   X-Lotus-Signature = hex(HMAC-SHA256(LOTUS_PIPELINE_SECRET, canonical))
 */

namespace Lotus\Pipeline;

use WP_Error;
use WP_REST_Request;

defined('ABSPATH') || exit;

final class RequestAuth
{
    public const KEY_ID = 'default';
    public const MAX_SKEW = 300;   // seconds either side of the server clock
    public const NONCE_TTL = 600;  // covers the whole +/- MAX_SKEW window

    public static function canonical_string(string $method, string $route, string $timestamp, string $nonce, string $body): string
    {
        return implode("\n", [strtoupper($method), $route, $timestamp, $nonce, hash('sha256', $body)]);
    }

    /** Verifies the signature and, on success, runs the rest of the request as lotus_bot. */
    public static function authorize(WP_REST_Request $request): bool|WP_Error
    {
        $secret = Secrets::pipeline();
        if ($secret === null) {
            return Secrets::not_configured();
        }

        $key_id = $request->get_header('X-Lotus-Key-Id');
        $timestamp = $request->get_header('X-Lotus-Timestamp');
        $nonce = $request->get_header('X-Lotus-Nonce');
        $signature = $request->get_header('X-Lotus-Signature');

        if ($key_id === null || $timestamp === null || $nonce === null || $signature === null) {
            return self::deny('lotus_bad_signature', 'Missing request signature headers.');
        }
        if ($key_id !== self::KEY_ID) {
            return self::deny('lotus_bad_signature', 'Unknown signing key.');
        }
        if (!preg_match('/^\d{1,12}$/D', $timestamp) || !preg_match('/^[0-9a-f]{32}$/D', $nonce) || !preg_match('/^[0-9a-f]{64}$/D', $signature)) {
            return self::deny('lotus_bad_signature', 'Malformed request signature headers.');
        }
        if (abs(time() - (int) $timestamp) > self::MAX_SKEW) {
            return self::deny('lotus_stale', 'Request timestamp is outside the allowed window.');
        }

        $canonical = self::canonical_string($request->get_method(), $request->get_route(), $timestamp, $nonce, $request->get_body());
        if (!hash_equals(hash_hmac('sha256', $canonical, $secret), $signature)) {
            return self::deny('lotus_bad_signature', 'Request signature does not match.');
        }
        // Only a correctly signed request may consume a nonce, so forgeries cannot burn real ones.
        if (!ReplayGuard::claim('nonce', $nonce, self::NONCE_TTL)) {
            return self::deny('lotus_replay', 'Request nonce has already been used.');
        }

        $bot_id = BotUser::ensure();
        if (is_wp_error($bot_id)) {
            return $bot_id;
        }
        wp_set_current_user($bot_id);
        return true;
    }

    private static function deny(string $code, string $message): WP_Error
    {
        return new WP_Error($code, $message, ['status' => 401]);
    }
}
