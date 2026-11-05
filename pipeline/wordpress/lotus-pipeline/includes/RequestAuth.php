<?php
/**
 * HMAC request signing for lotus/v1.
 *
 *   canonical = METHOD \n ROUTE \n TIMESTAMP \n NONCE \n hex(sha256(raw body))
 *   X-Lotus-Signature = hex(HMAC-SHA256(LOTUS_PIPELINE_SECRET, canonical))
 *
 * Signatures are checked on rest_authentication_errors, where WordPress decides who the
 * request is, so "REST requires login" hardening sees an authenticated bot rather than an
 * anonymous caller. The permission_callback then only confirms that this exact request was
 * verified. Query parameters are not signed, so signed requests may not carry any (other
 * than rest_route for plain permalinks), and neither may they override the HTTP method.
 */

namespace Lotus\Pipeline;

use WP_Error;
use WP_REST_Request;
use WP_REST_Server;

defined('ABSPATH') || exit;

final class RequestAuth
{
    public const KEY_ID = 'default';
    public const MAX_SKEW = 300;   // seconds either side of the server clock
    public const NONCE_TTL = 600;  // covers the whole +/- MAX_SKEW window
    private const HEADERS = ['key_id' => 'X-Lotus-Key-Id', 'timestamp' => 'X-Lotus-Timestamp', 'nonce' => 'X-Lotus-Nonce', 'signature' => 'X-Lotus-Signature'];

    /** [method, route, sha256(body)] of the request verified in this PHP process, if any. */
    private static ?array $verified = null;

    public static function canonical_string(string $method, string $route, string $timestamp, string $nonce, string $body): string
    {
        return implode("\n", [strtoupper($method), $route, $timestamp, $nonce, hash('sha256', $body)]);
    }

    /** rest_authentication_errors filter: decides authentication for lotus/v1 routes. */
    public static function authenticate(mixed $result): mixed
    {
        $route = $GLOBALS['wp']->query_vars['rest_route'] ?? null;
        if (!is_string($route)) {
            return $result;
        }
        $route = untrailingslashit($route) ?: '/'; // what rest_api_loaded() passes to serve_request()
        if (!str_starts_with($route, '/' . RestController::REST_NAMESPACE . '/')) {
            return $result;
        }

        $headers = [];
        foreach (self::HEADERS as $field => $name) {
            $server_key = 'HTTP_' . strtoupper(str_replace('-', '_', $name));
            $headers[$field] = isset($_SERVER[$server_key]) ? wp_unslash($_SERVER[$server_key]) : null;
        }
        if (isset($_SERVER['HTTP_X_HTTP_METHOD_OVERRIDE'])) {
            return self::deny('lotus_bad_signature', 'Signed requests cannot override the HTTP method.');
        }
        $method = strtoupper((string) ($_SERVER['REQUEST_METHOD'] ?? ''));
        return self::verify($method, $route, WP_REST_Server::get_raw_data(), $headers, wp_unslash($_GET));
    }

    /**
     * permission_callback of every signed route. Normally the request was verified on
     * rest_authentication_errors; requests dispatched without it (rest_do_request()) are
     * verified here instead.
     */
    public static function authorize(WP_REST_Request $request): bool|WP_Error
    {
        $method = strtoupper($request->get_method());
        if (self::$verified === [$method, $request->get_route(), hash('sha256', $request->get_body())]) {
            return true;
        }
        $headers = [];
        foreach (self::HEADERS as $field => $name) {
            $headers[$field] = $request->get_header($name);
        }
        return self::verify($method, $request->get_route(), $request->get_body(), $headers, $request->get_query_params());
    }

    /**
     * Checks one signed request and, on success, makes lotus_bot the current user.
     *
     * @param array<string, ?string> $headers key_id, timestamp, nonce, signature
     */
    private static function verify(string $method, string $route, string $body, array $headers, array $query): bool|WP_Error
    {
        $secret = Secrets::pipeline();
        if ($secret === null) {
            return Secrets::not_configured();
        }

        ['key_id' => $key_id, 'timestamp' => $timestamp, 'nonce' => $nonce, 'signature' => $signature] = $headers;
        if (!is_string($key_id) || !is_string($timestamp) || !is_string($nonce) || !is_string($signature)) {
            return self::deny('lotus_bad_signature', 'Missing request signature headers.');
        }
        if ($key_id !== self::KEY_ID) {
            return self::deny('lotus_bad_signature', 'Unknown signing key.');
        }
        if (!preg_match('/^\d{1,12}$/D', $timestamp) || !preg_match('/^[0-9a-f]{32}$/D', $nonce) || !preg_match('/^[0-9a-f]{64}$/D', $signature)) {
            return self::deny('lotus_bad_signature', 'Malformed request signature headers.');
        }
        if (array_diff(array_keys($query), ['rest_route']) !== []) {
            return self::deny('lotus_bad_signature', 'Signed requests cannot carry query parameters.');
        }
        if (abs(time() - (int) $timestamp) > self::MAX_SKEW) {
            return self::deny('lotus_stale', 'Request timestamp is outside the allowed window.');
        }

        $canonical = self::canonical_string($method, $route, $timestamp, $nonce, $body);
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
        self::$verified = [$method, $route, hash('sha256', $body)];
        return true;
    }

    private static function deny(string $code, string $message): WP_Error
    {
        return new WP_Error($code, $message, ['status' => 401]);
    }
}
