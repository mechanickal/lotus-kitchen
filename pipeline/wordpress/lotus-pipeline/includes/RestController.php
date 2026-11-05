<?php
/**
 * lotus/v1 routes. Every route requires a signed request (RequestAuth) and runs as lotus_bot.
 *
 *   GET  /settings                    live settings
 *   POST /changesets                  validate + stage, returns preview token
 *   GET  /changesets/{id}             changeset record
 *   POST /changesets/{id}/publish     apply, with a founder approval JWT bound to the SHA-256
 *   POST /changesets/{id}/rollback    restore the pre-publish snapshot (signature only; logged and alerted)
 *   GET  /integrity                   compare managed state with the recorded fingerprint
 *
 * The changeset id is read from the signed route only (get_url_params()), never from
 * WordPress's merged parameters, where an unsigned ?id= would take precedence.
 */

namespace Lotus\Pipeline;

use WP_Error;
use WP_REST_Request;
use WP_REST_Response;
use WP_REST_Server;
use Throwable;

defined('ABSPATH') || exit;

final class RestController
{
    public const REST_NAMESPACE = 'lotus/v1';
    private const ID_PATTERN = '(?P<id>cs_[0-9a-f]{12})';
    private const MAX_CR_ID_LENGTH = 128;
    private const RETRY_AFTER_SECONDS = 5;
    public const LOCK = 'publish';

    public static function register_routes(): void
    {
        $routes = [
            '/settings' => [WP_REST_Server::READABLE, 'get_settings'],
            '/changesets' => [WP_REST_Server::CREATABLE, 'create_changeset'],
            '/changesets/' . self::ID_PATTERN => [WP_REST_Server::READABLE, 'get_changeset'],
            '/changesets/' . self::ID_PATTERN . '/publish' => [WP_REST_Server::CREATABLE, 'publish_changeset'],
            '/changesets/' . self::ID_PATTERN . '/rollback' => [WP_REST_Server::CREATABLE, 'rollback_changeset'],
            '/integrity' => [WP_REST_Server::READABLE, 'get_integrity'],
        ];
        foreach ($routes as $route => [$methods, $handler]) {
            register_rest_route(self::REST_NAMESPACE, $route, [
                'methods' => $methods,
                'callback' => [self::class, $handler],
                'permission_callback' => [RequestAuth::class, 'authorize'],
            ]);
        }
    }

    public static function get_settings(): WP_REST_Response
    {
        return new WP_REST_Response(['schema_version' => Catalog::SCHEMA_VERSION, 'settings' => Settings::current()]);
    }

    /** Compares the live managed state with the fingerprint recorded at the last publish or rollback. */
    public static function get_integrity(): WP_REST_Response
    {
        return Integrity::rest();
    }

    public static function create_changeset(WP_REST_Request $request): WP_REST_Response|WP_Error
    {
        // Parse the exact bytes that were signed, not WordPress's merged parameters.
        $body = json_decode($request->get_body(), true, 32);
        $errors = self::request_errors($body);
        if ($errors === []) {
            $errors = Ops::validate($body['ops']);
        }
        if ($errors !== []) {
            return new WP_Error('lotus_invalid', 'The changeset is invalid.', ['status' => 400, 'errors' => $errors]);
        }

        $conflicts = Ops::conflicts($body['ops']);
        if ($conflicts !== []) {
            return self::conflict($conflicts);
        }

        $sha256 = CanonicalJson::sha256($body['ops']);
        $created = Changesets::create($body['cr_id'], $body['ops'], $sha256, Ops::content_hashes($body['ops']));
        if (is_wp_error($created)) {
            return $created;
        }
        [$changeset, $token] = $created;
        Audit::append($changeset, Audit::BOT_ACTOR, 'staged', ['cr_id' => $changeset->cr_id, 'sha256' => $sha256, 'ops' => count($changeset->ops)]);

        return new WP_REST_Response([
            'id' => $changeset->id,
            'sha256' => $sha256,
            'status' => $changeset->status,
            'preview_token' => $token,
            'preview_url' => home_url('/?' . Preview::QUERY_VAR . '=' . $token),
            'expires_at' => $changeset->preview_expires_at,
        ], 201);
    }

    public static function get_changeset(WP_REST_Request $request): WP_REST_Response|WP_Error
    {
        $changeset = Changesets::find(self::changeset_id($request));
        return $changeset ? new WP_REST_Response($changeset->to_response()) : self::not_found();
    }

    public static function publish_changeset(WP_REST_Request $request): WP_REST_Response|WP_Error
    {
        $changeset = Changesets::find(self::changeset_id($request));
        if ($changeset === null) {
            return self::not_found();
        }
        $body = json_decode($request->get_body(), true);
        $approval = Approval::verify(is_array($body) ? ($body['approval_token'] ?? null) : null, $changeset);
        if (is_wp_error($approval)) {
            return $approval;
        }

        return self::locked(static function () use ($changeset, $approval) {
            $changeset = Changesets::refresh($changeset);
            $actor = Audit::founder($approval['sub']);
            if (Approval::already_used($approval)) {
                return Approval::replayed();
            }
            if ($changeset->status !== Changeset::STAGED) {
                return self::bad_state($changeset, 'publish');
            }
            if (time() >= $changeset->preview_expires_at) {
                return new WP_Error('lotus_preview_expired', 'The preview has expired; stage the change again so the founder approves what they can see.', ['status' => 409]);
            }
            $conflicts = Ops::conflicts($changeset->ops, $changeset->base_hashes);
            if ($conflicts !== []) {
                Audit::append($changeset, $actor, 'publish_conflict', ['conflicts' => $conflicts]);
                return self::conflict($conflicts);
            }
            // Every check passed: only now is the single-use approval spent.
            $replayed = Approval::claim($approval);
            if ($replayed !== null) {
                return $replayed;
            }

            $changeset = Changesets::mark_publishing($changeset, Ops::snapshot($changeset->ops));
            Audit::append($changeset, $actor, 'publishing', ['jti' => $approval['jti'], 'sha256' => $changeset->sha256]);
            PublishRecovery::arm($changeset);
            try {
                $applied = Ops::apply($changeset->ops);
            } catch (Throwable $error) {
                $applied = new WP_Error('lotus_apply_failed', $error->getMessage());
            }
            if (is_wp_error($applied)) {
                PublishRecovery::disarm();
                $undone = !is_wp_error(Ops::restore($changeset->snapshot));
                $changeset = Changesets::mark_failed($changeset);
                Audit::append($changeset, $actor, 'publish_failed', ['error' => $applied->get_error_message(), 'undone' => $undone]);
                CachePurge::after_change($changeset);
                $message = $undone ? 'Publishing failed and was undone.' : 'Publishing failed and could not be fully undone; roll it back or see the audit trail.';
                return new WP_Error('lotus_apply_failed', $message, ['status' => 500]);
            }

            $changeset = Changesets::mark_published($changeset, Ops::content_hashes($changeset->ops));
            PublishRecovery::disarm();
            Audit::append($changeset, $actor, 'published', ['jti' => $approval['jti'], 'sha256' => $changeset->sha256]);
            CachePurge::after_change($changeset);
            return new WP_REST_Response(['id' => $changeset->id, 'status' => $changeset->status, 'applied_at' => $changeset->published_at]);
        });
    }

    /**
     * Restores the pre-publish snapshot. A published changeset is only rolled back while every
     * target still holds what it published; a publish that failed or died mid-apply
     * ("failed" / "publishing") can always be restored, which is how staff recover it.
     */
    public static function rollback_changeset(WP_REST_Request $request): WP_REST_Response|WP_Error
    {
        $changeset = Changesets::find(self::changeset_id($request));
        if ($changeset === null) {
            return self::not_found();
        }

        return self::locked(static function () use ($changeset) {
            $changeset = Changesets::refresh($changeset);
            $recovering = in_array($changeset->status, [Changeset::PUBLISHING, Changeset::FAILED], true);
            if ($changeset->status !== Changeset::PUBLISHED && !$recovering) {
                return self::bad_state($changeset, 'roll back');
            }
            if (!$recovering) {
                $conflicts = Ops::rollback_conflicts($changeset->ops, $changeset->published_hashes);
                if ($conflicts !== []) {
                    Audit::append($changeset, Audit::BOT_ACTOR, 'rollback_conflict', ['conflicts' => $conflicts]);
                    return self::conflict($conflicts, 'The site changed after this changeset was published; rolling it back would undo that change.');
                }
            }
            $restored = Ops::restore($changeset->snapshot);
            if (is_wp_error($restored)) {
                Audit::append($changeset, Audit::BOT_ACTOR, 'rollback_failed', ['error' => $restored->get_error_message()]);
                return new WP_Error('lotus_apply_failed', 'Rollback failed.', ['status' => 500]);
            }
            $changeset = Changesets::mark_rolled_back($changeset);
            Audit::append($changeset, Audit::BOT_ACTOR, 'rolled_back');
            // Rollback needs only the pipeline signature (so the orchestrator can undo a failed smoke
            // test unattended), and it re-records the fingerprint, so the integrity check sees nothing
            // wrong. Every rollback is therefore also logged and alerted for the off-host side to match
            // against the rollbacks it actually asked for.
            $entry = SecurityLog::append(Audit::BOT_ACTOR, 'rolled_back', ['changeset' => $changeset->id, 'cr_id' => $changeset->cr_id]);
            Alert::send('rolled_back', $entry);
            CachePurge::after_change($changeset);
            return new WP_REST_Response(['id' => $changeset->id, 'status' => $changeset->status]);
        });
    }

    /** Request-level checks; op_index is -1 because these errors are not about a single op. */
    private static function request_errors(mixed $body): array
    {
        $error = static fn(string $field, string $reason): array => [['op_index' => -1, 'field' => $field, 'reason' => $reason]];

        if (!is_array($body) || CanonicalJson::is_list($body)) {
            return $error('body', 'must be a JSON object');
        }
        $unknown = array_diff(array_keys($body), ['cr_id', 'ops']);
        if ($unknown !== []) {
            return $error((string) reset($unknown), 'is not a field of a changeset');
        }
        $cr_id = $body['cr_id'] ?? null;
        if (!is_string($cr_id) || $cr_id === '' || strlen($cr_id) > self::MAX_CR_ID_LENGTH || !CanonicalJson::is_portable_string($cr_id)) {
            return $error('cr_id', 'must be a non-empty string of at most ' . self::MAX_CR_ID_LENGTH . ' bytes');
        }
        $ops = $body['ops'] ?? null;
        if (!is_array($ops) || !CanonicalJson::is_list($ops) || $ops === [] || count($ops) > Ops::MAX_OPS) {
            return $error('ops', 'must be a list of 1 to ' . Ops::MAX_OPS . ' ops');
        }
        return [];
    }

    /** Runs $callback holding the site-wide publish/rollback lock, reading settings fresh. */
    private static function locked(callable $callback): WP_REST_Response|WP_Error
    {
        if (!Mutex::wait(self::LOCK)) {
            $busy = rest_convert_error_to_response(new WP_Error('lotus_busy', 'Another publish or rollback is in progress; retry shortly.', ['status' => 503]));
            $busy->header('Retry-After', (string) self::RETRY_AFTER_SECONDS);
            return $busy;
        }
        try {
            Settings::reload();
            return $callback();
        } finally {
            Mutex::release(self::LOCK);
        }
    }

    private static function conflict(array $conflicts, string $message = 'The site changed after this changeset was planned.'): WP_Error
    {
        return new WP_Error('lotus_conflict', $message, ['status' => 409, 'errors' => $conflicts]);
    }

    /** The id from the signed route, never from the (unsigned) query string. */
    private static function changeset_id(WP_REST_Request $request): string
    {
        return (string) ($request->get_url_params()['id'] ?? '');
    }

    private static function bad_state(Changeset $changeset, string $action): WP_Error
    {
        return new WP_Error('lotus_bad_state', "Cannot {$action} a changeset that is {$changeset->status}.", ['status' => 409]);
    }

    private static function not_found(): WP_Error
    {
        return new WP_Error('lotus_not_found', 'No such changeset.', ['status' => 404]);
    }
}
