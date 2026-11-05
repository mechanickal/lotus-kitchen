<?php
/**
 * lotus/v1 routes. Every route requires a signed request (RequestAuth) and runs as lotus_bot.
 *
 *   GET  /settings                    live settings
 *   POST /changesets                  validate + stage, returns preview token
 *   GET  /changesets/{id}             changeset record
 *   POST /changesets/{id}/publish     apply, with a founder approval JWT bound to the SHA-256
 *   POST /changesets/{id}/rollback    restore the pre-publish snapshot
 */

namespace Lotus\Pipeline;

use WP_Error;
use WP_REST_Request;
use WP_REST_Response;
use WP_REST_Server;

defined('ABSPATH') || exit;

final class RestController
{
    public const REST_NAMESPACE = 'lotus/v1';
    private const ID_PATTERN = '(?P<id>cs_[0-9a-f]{12})';
    private const MAX_CR_ID_LENGTH = 128;
    private const LOCK = 'publish';

    public static function register_routes(): void
    {
        $routes = [
            '/settings' => [WP_REST_Server::READABLE, 'get_settings'],
            '/changesets' => [WP_REST_Server::CREATABLE, 'create_changeset'],
            '/changesets/' . self::ID_PATTERN => [WP_REST_Server::READABLE, 'get_changeset'],
            '/changesets/' . self::ID_PATTERN . '/publish' => [WP_REST_Server::CREATABLE, 'publish_changeset'],
            '/changesets/' . self::ID_PATTERN . '/rollback' => [WP_REST_Server::CREATABLE, 'rollback_changeset'],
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
        $created = Changesets::create($body['cr_id'], $body['ops'], $sha256);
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
        $changeset = Changesets::find($request['id']);
        return $changeset ? new WP_REST_Response($changeset->to_response()) : self::not_found();
    }

    public static function publish_changeset(WP_REST_Request $request): WP_REST_Response|WP_Error
    {
        $changeset = Changesets::find($request['id']);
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
            if ($changeset->status !== Changeset::STAGED) {
                return self::bad_state($changeset, 'publish');
            }
            $conflicts = Ops::conflicts($changeset->ops);
            if ($conflicts !== []) {
                Audit::append($changeset, Audit::founder($approval['sub']), 'publish_conflict', ['conflicts' => $conflicts]);
                return self::conflict($conflicts);
            }

            $snapshot = Ops::snapshot($changeset->ops);
            $applied = Ops::apply($changeset->ops);
            if (is_wp_error($applied)) {
                $undone = !is_wp_error(Ops::restore($snapshot));
                Audit::append($changeset, Audit::founder($approval['sub']), 'publish_failed', ['error' => $applied->get_error_message(), 'undone' => $undone]);
                $message = $undone ? 'Publishing failed and was undone.' : 'Publishing failed and could not be fully undone; see the audit trail.';
                return new WP_Error('lotus_apply_failed', $message, ['status' => 500]);
            }

            $changeset = Changesets::mark_published($changeset, $snapshot);
            Audit::append($changeset, Audit::founder($approval['sub']), 'published', ['jti' => $approval['jti'], 'sha256' => $changeset->sha256]);
            return new WP_REST_Response(['id' => $changeset->id, 'status' => $changeset->status, 'applied_at' => $changeset->published_at]);
        });
    }

    public static function rollback_changeset(WP_REST_Request $request): WP_REST_Response|WP_Error
    {
        $changeset = Changesets::find($request['id']);
        if ($changeset === null) {
            return self::not_found();
        }

        return self::locked(static function () use ($changeset) {
            $changeset = Changesets::refresh($changeset);
            if ($changeset->status !== Changeset::PUBLISHED) {
                return self::bad_state($changeset, 'roll back');
            }
            $restored = Ops::restore($changeset->snapshot);
            if (is_wp_error($restored)) {
                Audit::append($changeset, Audit::BOT_ACTOR, 'rollback_failed', ['error' => $restored->get_error_message()]);
                return new WP_Error('lotus_apply_failed', 'Rollback failed.', ['status' => 500]);
            }
            $changeset = Changesets::mark_rolled_back($changeset);
            Audit::append($changeset, Audit::BOT_ACTOR, 'rolled_back');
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
            return new WP_Error('lotus_busy', 'Another publish or rollback is in progress; retry shortly.', ['status' => 503]);
        }
        try {
            Settings::reload();
            return $callback();
        } finally {
            Mutex::release(self::LOCK);
        }
    }

    private static function conflict(array $conflicts): WP_Error
    {
        return new WP_Error('lotus_conflict', 'The site changed after this changeset was planned.', ['status' => 409, 'errors' => $conflicts]);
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
