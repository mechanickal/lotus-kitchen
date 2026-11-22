<?php
/**
 * Founder approval tokens: HS256 JWTs bound to one changeset and its SHA-256.
 *
 *   header {"alg":"HS256","typ":"JWT"}   claims {"tid","aud","cs","cs_sha256","sub","exp","jti"}
 *
 * "aud" names the site the approval is for. When wp-config defines LOTUS_SITE_ID, a token
 * whose aud differs is refused, so an approval link for one client's site can never publish
 * on another client's site (docs/ai-agency/MULTI-SITE.md). "tid" (the tenant) is checked by
 * the orchestrator; the site only needs to know itself.
 *
 * Only HS256 is accepted and the algorithm is never taken from the token, so "alg":"none"
 * or algorithm-confusion tokens fail. Each jti can be used once: verify() checks the token,
 * and the publish handler claims the jti only when it is about to apply, so a busy lock, a
 * conflict or an expired preview leaves the founder's approval usable for a retry.
 */

namespace Lotus\Pipeline;

use WP_Error;

defined('ABSPATH') || exit;

final class Approval
{
    private const MAX_CLAIM_LENGTH = 128;

    /** @return array{sub: string, jti: string, exp: int}|WP_Error The verified claims (the jti is not claimed). */
    public static function verify(mixed $token, Changeset $changeset): array|WP_Error
    {
        $secret = Secrets::approval();
        if ($secret === null) {
            return Secrets::not_configured();
        }
        if (!is_string($token) || substr_count($token, '.') !== 2) {
            return self::invalid('approval_token must be a JWT');
        }

        [$header_b64, $claims_b64, $signature_b64] = explode('.', $token);
        $header = self::decode_json($header_b64);
        if (($header['alg'] ?? null) !== 'HS256' || ($header['typ'] ?? 'JWT') !== 'JWT') {
            return self::invalid('approval token must be an HS256 JWT');
        }
        $signature = self::base64url_decode($signature_b64);
        $expected = hash_hmac('sha256', $header_b64 . '.' . $claims_b64, $secret, true);
        if ($signature === null || !hash_equals($expected, $signature)) {
            return self::invalid('approval token signature does not match');
        }

        $claims = self::decode_json($claims_b64);
        if ($claims === null) {
            return self::invalid('approval token claims are not a JSON object');
        }
        foreach (['sub', 'jti'] as $name) {
            $value = $claims[$name] ?? null;
            if (!is_string($value) || $value === '' || strlen($value) > self::MAX_CLAIM_LENGTH || !CanonicalJson::is_portable_string($value)) {
                return self::invalid("approval token claim {$name} is missing or malformed");
            }
        }
        if (!is_int($claims['exp'] ?? null) || $claims['exp'] <= time()) {
            return self::invalid('approval token has expired');
        }
        $site_id = Secrets::site_id();
        if ($site_id !== null && ($claims['aud'] ?? null) !== $site_id) {
            return self::invalid('approval token was issued for a different site');
        }
        if (($claims['cs'] ?? null) !== $changeset->id || ($claims['cs_sha256'] ?? null) !== $changeset->sha256) {
            return self::invalid('approval token was issued for a different changeset');
        }
        return ['sub' => $claims['sub'], 'jti' => $claims['jti'], 'exp' => $claims['exp']];
    }

    public static function already_used(array $claims): bool
    {
        return ReplayGuard::seen('jti', $claims['jti']);
    }

    /** Spends the token. Returns a 403 error if another request spent it first. */
    public static function claim(array $claims): ?WP_Error
    {
        return ReplayGuard::claim('jti', $claims['jti'], $claims['exp'] - time()) ? null : self::replayed();
    }

    public static function replayed(): WP_Error
    {
        return new WP_Error('lotus_approval_replay', 'This approval token has already been used.', ['status' => 403]);
    }

    private static function invalid(string $message): WP_Error
    {
        return new WP_Error('lotus_approval_invalid', ucfirst($message) . '.', ['status' => 403]);
    }

    private static function decode_json(string $segment): ?array
    {
        $json = self::base64url_decode($segment);
        $value = $json === null ? null : json_decode($json, true);
        return is_array($value) && !CanonicalJson::is_list($value) ? $value : null;
    }

    /** Strict base64url without padding, as JWTs use. */
    private static function base64url_decode(string $value): ?string
    {
        if (!preg_match('/^[A-Za-z0-9_-]+$/D', $value)) {
            return null;
        }
        $decoded = base64_decode(strtr($value, '-_', '+/'), true);
        return $decoded === false ? null : $decoded;
    }
}
