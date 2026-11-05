# Lotus Pipeline: WordPress side (`lotus/v1` mu-plugin)

The Lotus Kitchen theme keeps its prices, hours, hero and CTA in one settings option, and its `style.css` says the
signed Lotus Pipeline mu-plugin validates and applies changes to it. This mu-plugin is that pipeline's WordPress end, as specified in
[§2.6 of the architecture](../../docs/ai-agency/README.md#26-wordpress-side-contract-lotusv1-mu-plugin):

- **Signed API.** Every call is HMAC-signed by the orchestrator and runs as `lotus_bot`, a user that can edit content and nothing else.
- **Typed changes only.** The API accepts three op types, validated against the same
  [settings catalog](../../docs/ai-agency/rag/lotus-kitchen/settings-catalog.json) the agents use, plus a Gutenberg block allow-list.
- **Preview on the live site.** A staged changeset renders behind a 24 h preview token, through the theme's real templates; once the preview has expired, publishing is refused.
- **Hash-bound publishing.** Publishing needs a founder approval JWT bound to the changeset's SHA-256. It stores a snapshot
  of what it overwrites before applying anything, so it can be rolled back; block edits also leave a native post revision.

No AI runs here. The plugin is deterministic code that checks everything the orchestrator sends.

## Install

Requires WordPress 6.2+ and PHP 8.0+, with post revisions enabled for any post the pipeline edits as blocks. WordPress
only auto-loads files directly inside `mu-plugins/`, so copy the directory and its loader:

```bash
cp -R pipeline/wordpress/lotus-pipeline            wp-content/mu-plugins/
cp    pipeline/wordpress/lotus-pipeline-loader.php wp-content/mu-plugins/
```

Add two different secrets to `wp-config.php`, each at least 32 characters (generate with `php -r 'echo bin2hex(random_bytes(32));'`):

```php
define('LOTUS_PIPELINE_SECRET', '…'); // HMAC key for API requests: held by the orchestrator
define('LOTUS_APPROVAL_SECRET', '…'); // HS256 key for founder approvals: see "Who can approve" below
```

The theme is the repository root. Deploy it from a `git archive` of the repository, not from a clone: `.gitattributes`
leaves `pipeline/` and `docs/` out of the archive, so the orchestrator, tests, dev scripts and evidence never end up
under `wp-content/themes/`.

```bash
git archive HEAD | tar -x -C wp-content/themes/lotus-kitchen
```

Page caches do not watch options, so a Tier 0 publish would stay invisible until the cache expires. After every
publish, failed publish and rollback the plugin purges WP Rocket, W3 Total Cache, WP Super Cache and LiteSpeed when they
are installed, and fires `do_action('lotus_pipeline_applied', $changeset)`; hosts with an edge cache or CDN hook that
action to purge it. A closure notice that expires at midnight (`closure_until`) is not purged by anything, so cache TTLs
should stay short on pages that show it.

Optional `wp-config.php` constants (`LOTUS_ALERT_WEBHOOK`, the break-glass switch, the hardening switches and the
application-password allow-list) are described under [Lockdown](#lockdown-only-the-pipeline-writes-managed-settings).

The plugin treats a missing secret as "not configured" and answers `503 lotus_not_configured`. It does the same for a secret
shorter than 32 characters, and for an approval secret equal to the pipeline secret, so it never runs with a weak key.

## Contract

Base URL `{site}/wp-json/lotus/v1`, or `{site}/?rest_route=/lotus/v1/…` on plain permalinks.

### Request signing

| Header | Value |
|---|---|
| `X-Lotus-Key-Id` | `default` |
| `X-Lotus-Timestamp` | Unix seconds |
| `X-Lotus-Nonce` | 32 lowercase hex characters |
| `X-Lotus-Signature` | lowercase hex `HMAC-SHA256(LOTUS_PIPELINE_SECRET, canonical)` |

```
canonical = METHOD \n ROUTE \n TIMESTAMP \n NONCE \n hex(sha256(raw body))
```

`ROUTE` is what `WP_REST_Request::get_route()` returns, e.g. `/lotus/v1/changesets/cs_0123456789ab/publish`: no
`/wp-json` prefix and no query string. A GET request signs an empty body. The server rejects a request with
`401 lotus_stale` if its timestamp is more than 300 s from the server clock, `401 lotus_replay` if its nonce was
already used in the last 600 s, and `401 lotus_bad_signature` for anything else: missing headers, an unknown key id,
a signature mismatch (compared with `hash_equals`), or any query parameter other than `rest_route`, including
`_method`, or an `X-HTTP-Method-Override` header. The query string is not signed, so it may not carry anything: WordPress
would otherwise let an unsigned `?id=` override the changeset id in the signed route. Handlers read the id from the
route only.

Signatures are checked on `rest_authentication_errors` (priority 1), where WordPress decides who a REST request is, so
the common "REST API requires login" hardening sees an authenticated bot rather than an anonymous caller. The
`permission_callback` then only confirms that this exact request (method, route, body) was verified.

### Changesets and their hash

```jsonc
{"op":"set_setting",        "key":"promo_lunch", "from":"10.00", "to":"12.00"}
{"op":"set_post_meta",      "post_id":12, "key":"lotus_meta_desc", "from":"…", "to":"…"}
{"op":"upsert_post_blocks", "post_id":41, "base_rev":118, "content":"<!-- wp:paragraph --><p>…</p><!-- /wp:paragraph -->"}
```

- `sha256` is the lowercase hex SHA-256 of the canonical JSON of `ops`, exactly as submitted. Canonical JSON sorts object
  keys recursively, has no whitespace, and escapes neither `/` nor non-ASCII: PHP `ksort` + `wp_json_encode(…, JSON_UNESCAPED_SLASHES|JSON_UNESCAPED_UNICODE)`,
  Python `json.dumps(x, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`.
- Values are strings, except `post_id` and `base_rev`, which are integers. Strings must not contain control characters
  (Unicode Cc, including newlines) or U+2028/U+2029, because PHP and Python would encode those differently. Each op
  has exactly the fields shown above.
- `from` and `base_rev` give optimistic concurrency. They must equal the live value (theme defaults merged with
  `lotus_settings_live`, the current meta value, or the newest revision ID as core REST reports it in
  `_links.predecessor-version`, autosaves included, 0 if none). If they don't, the
  server answers `409 lotus_conflict` at stage time and again at publish time.
- A revision ID misses some edits: an autosave is updated in place (same ID), and with revisions off it is always 0.
  So the server also records the SHA-256 of each target post's content when staging, and publish is a
  `409 lotus_conflict` on `base_rev` if the content changed since. `upsert_post_blocks` is refused (`400`, field
  `base_rev`) for a post whose revisions are disabled.
- A post or page that someone has open in the block editor (core's post lock) is a `409 lotus_conflict` on `post_id`,
  at stage and at publish: their next save would silently overwrite the change.

### Endpoints

| Method and route | Success | Errors |
|---|---|---|
| `GET /settings` | `200 {"schema_version","settings":{key: string}}` | |
| `POST /changesets` `{"cr_id","ops":[1..20]}` | `201 {"id":"cs_<12 hex>","sha256","status":"staged","preview_token","preview_url","expires_at"}` | `400 lotus_invalid` with `data.errors[] = {op_index, field, reason}` (`op_index` is -1 for request-level errors), `409 lotus_conflict` |
| `GET /changesets/{id}` | `200 {"id","cr_id","sha256","status","ops","created_at","published_at"}` | `404 lotus_not_found` |
| `POST /changesets/{id}/publish` `{"approval_token"}` | `200 {"id","status":"published","applied_at"}` | `403 lotus_approval_invalid`, `403 lotus_approval_replay`, `409 lotus_bad_state`, `409 lotus_preview_expired`, `409 lotus_conflict` (nothing applied), `503 lotus_busy` with `Retry-After` (nothing applied), `500 lotus_apply_failed` (undone) |
| `POST /changesets/{id}/rollback` | `200 {"id","status":"rolled_back"}` | `409 lotus_bad_state`, `409 lotus_conflict` (a target changed since publish) |
| `GET /integrity` | `200 {"status":"ok"\|"tampered"\|"no_baseline","expected","actual","checked_at","diff_keys":[…]}` (see [Lockdown](#lockdown-only-the-pipeline-writes-managed-settings)) | |

Rollback needs only the request signature, not a founder approval, so the orchestrator can undo a failed smoke test
unattended. Every successful rollback is therefore also written to the site security log as `rolled_back` and sent to
`LOTUS_ALERT_WEBHOOK`, because the integrity check cannot see it (rollback re-records the fingerprint).

Changeset status: `staged` → `publishing` → `published` → `rolled_back`, or `publishing` → `failed`. `publishing` is
written, with the snapshot, before anything is applied. If applying fails, or the request dies mid-apply (a fatal error
or timeout in another plugin's `save_post` hook), the snapshot is put back, the changeset becomes `failed` and the lock is
released; the fatal case is handled by a shutdown function. A `failed` changeset, or one left in `publishing` by a killed
process, can still be rolled back, which restores the snapshot again.

A published changeset is rolled back only while every target still holds what it published (the setting, the meta
value, or the post content hash recorded at publish). Otherwise rollback is `409 lotus_conflict`: undoing an older change
would silently revert a newer one, or a human edit.

**Approval JWT.** The header must be `{"alg":"HS256","typ":"JWT"}`; no other algorithm is accepted. The token is
base64url without padding and signed with `LOTUS_APPROVAL_SECRET`. Its claims are `{cs, cs_sha256, sub, exp, jti}`.
`cs` and `cs_sha256` must match the changeset, `exp` must be in the future, and each `jti` works once. The `jti` is
spent only when every other check has passed and the change is about to be applied, so `lotus_busy`, a conflict or
an expired preview leaves the approval usable for a retry. The preview must still be open: approving something the
founder can no longer see is `409 lotus_preview_expired`. The audit trail records the founder as `founder:<sub>`.

**Preview.** Any front-end URL with `?lotus_preview=<token>` renders the staged values while the changeset is staged,
for up to 24 h. Settings come through `pre_option_lotus_settings_live`, the meta description through
`get_post_metadata`, and post content through `the_content`. These responses carry `X-Robots-Tag: noindex`,
`Cache-Control: no-store`, `Referrer-Policy: no-referrer` and a robots `noindex` meta tag, define `DONOTCACHEPAGE`
and call `nocache_headers()`, which is what page-cache plugins check. An unknown, expired or
already-published token renders the normal page, so the response gives away nothing about the token.

**Storage.** Changesets live in a non-public `lotus_changeset` post type with protected meta. The type has its own
capabilities (`capability_type` `lotus_changeset`, granted to no role), so editors cannot read or delete changesets through
XML-RPC or other generic post APIs, and `pre_delete_post`/`pre_trash_post` refuse to delete one at all. The database
stores only the preview token's SHA-256. Every state change appends an audit row `{at, actor, action, detail}`:
`staged`, `publishing`, `published`, `publish_conflict`, `publish_failed`, `rollback_conflict`, `rolled_back` or
`rollback_failed`.

### Validation rules

Settings follow the catalog. `tests/catalog_parity_test.php` fails if `includes/Catalog.php` drifts from the JSON.

| Type | Rule |
|---|---|
| decimal | `^\d{1,3}\.\d{2}$` (end-anchored, so a trailing newline fails), within `min`..`max` |
| string | must be non-blank unless `allow_empty`; at most `max_length` characters; plain text, so no `<` or `>` |
| date | a real calendar date in `YYYY-MM-DD` form; `""` when `allow_empty` |
| url | either a site path starting with `/` (not `//`), or an `https://` URL whose host is `lotuskitchen.sg`, `wa.me` or `chope.co`, or a subdomain of one. No whitespace, backslashes (`/\evil.com` is `//evil.com` to a browser) or `user@host` |

`set_post_meta` accepts only `lotus_meta_desc`, on posts and pages that `lotus_bot` may edit. The value can be at most 155
characters, and the registered `sanitize_text_field` must leave it unchanged, so the stored text is exactly the approved text.
`upsert_post_blocks` content must be blocks of these types only: `core/heading`, `core/paragraph`, `core/list`,
`core/list-item`, `core/quote`, `core/image`, `core/shortcode` and `core/separator`. Nested blocks are checked too, and
each block may only hold the tags its type produces (a paragraph: `p`, `a`, `strong`, `em`, `br`; a separator: `hr`;
and so on, see `BlockPolicy::ALLOWED_TAGS`). The content is rejected if it has HTML outside blocks, `on*` or `style`
attributes, a `style`, `className` or `anchor` block attribute, a class name WordPress does not write itself (only
`wp-*`, `has-*`, `size-*`, `align*`), or any shortcode other than `[lotus_promo type="lunch|brunch"]` (a
`core/shortcode` block holds exactly one). Links (`href`, `cite`) must be site paths or point at the site's host or the
catalog's URL hosts; images (`src`, `srcset`) must be served by the site; every URL must use a protocol kses keeps (no
`javascript:` or `data:`, entity-encoded forms included). The orchestrator's `validate_markup()` applies the same rules.

## Security model

| Threat | Control |
|---|---|
| Forged or altered API calls | HMAC over method, route, timestamp, nonce and body hash; signed requests may not carry query parameters or method overrides, which the signature does not cover. A nonce is only spent once the signature checks out, so forged requests cannot burn real ones. |
| Replayed calls | ±300 s timestamp window plus a 600 s nonce memory. Nonces and approval `jti`s are claimed with an `INSERT IGNORE` on a unique `wp_options` row, so concurrent copies of one request cannot both pass; an object cache is not used because Redis/Memcached may evict early and APCu is per server. |
| A compromised orchestrator | Server-side validation means it cannot write `javascript:` URLs, `promo_lunch = abc`, HTML settings, off-site links, third-party images, other plugins' shortcodes or script blocks. Whether it can publish depends on who holds `LOTUS_APPROVAL_SECRET`, below. |
| Approve one thing, publish another | The JWT is bound to the hash of the ops, and only works while the preview is open. The preview renders content through the same kses filter that `wp_update_post` applies for `lotus_bot`, so what the founder previews is what gets stored. |
| Excessive privilege | Requests run as `lotus_bot`, whose role has 7 capabilities (`read` plus six `edit_*`) and no `manage_options`, `unfiltered_html`, `publish_*`, `install_*` or `edit_theme_options`. The role and user are reset on every request if anyone widened them. |
| Someone else using the bot | The plugin records the ID of the account it created and never adopts another account named `lotus_bot` (`503 lotus_bot_conflict`), so a pre-registered `lotus_bot` cannot inherit its rights. Password and XML-RPC logins are refused (`authenticate`), auth cookies and application passwords never resolve to the bot (`determine_current_user`, `wp_is_application_passwords_available_for_user`), and adopting or resetting the account ends its sessions and deletes its application passwords. |
| Editors erasing history | Changesets have their own capabilities, granted to no role, and cannot be deleted or trashed, so the snapshot (founder undo) and the audit trail survive. |
| Lost updates and races | `from`/`base_rev` and the staged content hash are checked at stage and again at publish, and a post open in the editor is a conflict. Publish and rollback hold a site-wide lock (an `INSERT IGNORE`, like core's `WP_Upgrader::create_lock()`); a stale lock is taken over with a compare-and-swap and released only by its owner, and settings are re-read once the lock is held. Rollback refuses to undo a changeset whose targets changed since. |
| Leaky previews | The preview token is 256-bit, stored only as a hash, valid only while staged and for 24 h, and served with noindex, no-store, no-referrer and `DONOTCACHEPAGE` |
| Edits made around the pipeline (wp-admin, leaked admin or application passwords, other plugins, SQL) | The managed settings are written only by publish and rollback; other writes through the options API are refused or undone and logged, and an integrity check detects what hooks cannot stop. Code already running inside WordPress is not stopped by either (see [Lockdown](#lockdown-only-the-pipeline-writes-managed-settings), "Limits"). |
| Bad publish | Compensating, not atomic: the snapshot is stored before anything is applied, and put back if applying fails or the request dies mid-apply (shutdown handler), leaving the changeset `failed` and the lock free. Rollback restores the snapshot byte for byte, without kses, because those bytes were already stored. Post content changes go through `wp_update_post`, so they get a native revision; settings and meta changes are covered by the snapshot only. |

**Who can approve.** HS256 is symmetric: any process holding `LOTUS_APPROVAL_SECRET` can mint approvals. In this
reference the orchestrator holds both secrets and mints the founder's token when it sends the preview (with `sub` set
to the tenant's approver), so **a compromised orchestrator can approve its own changesets**; the second secret only
separates request signing from approvals inside WordPress. No agent has a publish tool, so a prompt injection alone
cannot use it. In production the founder-facing approval gateway holds the approval key: it authenticates the founder,
shows a confirm page and mints the token only on POST (so link scanners cannot approve), with `sub` set to the
authenticated founder. Moving to an asymmetric algorithm (EdDSA or ES256) would let WordPress and the orchestrator hold
only the public key.

## Lockdown: only the pipeline writes managed settings

The signed API only protects itself. Without more, an administrator in wp-admin, a leaked admin or application
password, another plugin or a database console could still change the price or the hours. Three layers close or watch
those paths. None of them is needed by the theme, which keeps working without the plugin.

**1. Settings lock (`SettingsGuard`).** `lotus_settings_live` and the integrity fingerprint are written only by
`Settings::save()` and `Integrity::record()`, inside `SettingsGuard::authorized()`, which works only while the request
holds the publish/rollback lock (it throws otherwise). Any other write is refused and recorded in the site security log
(`lotus_security_log`, last 200 entries) as `blocked_direct_write`, with the actor (`user:<id>`, or `unknown` for cron and
scripts), the context (`rest`, `wp-admin`, `wp-cli`…), the API used and the keys it tried to change:

- `update_option()`, which is what options.php, core's `/wp/v2/settings` and most plugins call: the last
  `pre_update_option` filter returns the old value, so core writes nothing and returns `false`. Option names are
  matched case-insensitively, as MySQL matches them, so `LOTUS_SETTINGS_LIVE` is not a way around.
- `add_option()` and `delete_option()` have no filter that can refuse them, so the guard undoes them in the action core
  fires right after (`added_option`, `deleted_option`) and clears the option caches.
- The options are also stripped from `register_setting()` (`show_in_rest` forced off) and from `allowed_options`, so
  even a plugin that registers them does not expose them on `/wp/v2/settings` or a settings screen.

Break-glass: `define('LOTUS_ALLOW_DIRECT_SETTINGS_WRITE', true);` in `wp-config.php` lets direct writes through and logs
them as `direct_write_allowed`. The integrity check then reports the site as tampered until a signed changeset
republishes, which is the point: an emergency edit stays visible until it goes through the pipeline.

**2. Tamper detection (`Integrity`).** After every publish, failed publish and rollback, the plugin stores the SHA-256 of
the canonical JSON of the managed state (the stored `lotus_settings_live` overrides and every `lotus_meta_desc` value),
the state itself, and an HMAC over both keyed with `LOTUS_PIPELINE_SECRET`. The check reads the state straight from the
database (no object cache, no option filters) and compares. It runs hourly on WP-Cron (`lotus_integrity_check`) and on
signed `GET /lotus/v1/integrity`, which answers `{"status","expected","actual","checked_at","diff_keys"}`. `diff_keys` names
what changed (`settings.promo_lunch`, `meta_desc.12`) and contains `_fingerprint` when the stored fingerprint's HMAC does
not verify. `status` is `no_baseline` only on a site that has never published (no `lotus_settings_live` row and no
changeset past `staged`); once it has, a missing or malformed fingerprint is `tampered` with `diff_keys: ["_fingerprint"]`.
A mismatch is logged as `integrity_mismatch` and alerted once per distinct tampered state. The "already reported" marker
(`lotus_integrity_reported`) is an HMAC under the pipeline secret, so an attacker who writes it cannot silence the alert;
deleting it only causes a repeat alert.

This catches what hooks cannot stop: SQL against `wp_options`, code that removes the guard's hooks, break-glass writes. A
database-only attacker cannot rewrite the fingerprint to match, because the HMAC key is in `wp-config.php`; an attacker who
can read that file or run PHP can. Detection is not prevention: the response is to roll back or republish through the
pipeline. Post content edited in the block editor is not fingerprinted; it keeps native revisions, and drift checks
refuse to publish over it.

**Limits (found by red-teaming).** `SettingsGuard::authorized()` is an in-process gate, not a security boundary: `Mutex`,
`Settings` and `Integrity` are ordinary PHP classes, so code already running in WordPress can take the publish lock, save
and re-record a valid fingerprint, and the check then reports `ok` without that code ever handling the secret. Everything
the check relies on is also in the database: an attacker with SQL access who deletes the fingerprint, the settings row and
every changeset record makes the site look never-published, can delete changeset records with their undo snapshots, and
can erase `lotus_security_log`. The answer to all of these is off the host (an orchestrator-held expected fingerprint and
changeset copy, and the alert receiver), none of which is built yet.

**Alerts.** With `define('LOTUS_ALERT_WEBHOOK', 'https://…');` every blocked or break-glass write, every rollback and every
new integrity mismatch is POSTed as JSON `{event, site, at, detail}` with `X-Lotus-Timestamp` and
`X-Lotus-Signature = hex(HMAC-SHA256(LOTUS_PIPELINE_SECRET, "lotus-alert-v1\n" + timestamp + "\n" + hex(sha256(body))))`,
so the orchestrator can verify it and flag the Trello card. The prefix keeps alert signatures distinct from request
signatures. The request has a 3 s timeout; the orchestrator-side receiver is not built yet.

**3. Hardening (`Hardening`).** On by default; define a constant as `false` in `wp-config.php` to turn one piece off.

| Constant | Effect |
|---|---|
| `LOTUS_HARDEN_XMLRPC` | XML-RPC exposes no `wp.*`, `metaWeblog.*` or `pingback.*` methods (`xmlrpc_methods` emptied, `xmlrpc_enabled` false; core still answers its inert `system.*` introspection methods), and no `X-Pingback` header |
| `LOTUS_HARDEN_USER_ENUMERATION` | `/wp/v2/users` answers 401 to anonymous callers, and the users sitemap is removed |
| `LOTUS_HARDEN_FILE_EDITS` | Nobody has `edit_themes`, `edit_plugins`, `edit_files`, or the install, upload, update and delete capabilities for plugins and themes (`map_meta_cap`). Background automatic updates do not check user capabilities and keep working. |
| `LOTUS_APPLICATION_PASSWORD_USERS` | Not set by default. When set (array, or comma-separated logins), only those users may have application passwords. `lotus_bot` never may. |

`define('DISALLOW_FILE_MODS', true);` in `wp-config.php` is stronger than `LOTUS_HARDEN_FILE_EDITS` (it stops core from
writing code files at all, but also turns off automatic updates) and is the recommended production setting, deployed with
the plugin. The capability filter is the default for sites that have not set it. An administrator can still activate
or deactivate plugins that are already installed; this pipeline is a mu-plugin, which wp-admin cannot deactivate.

## Behaviour beyond the written contract

- `GET /integrity`, the settings lock and the hardening above are additions to the v2 contract.

These choices fill gaps in the contract or tighten it. The orchestrator team should know about them:

- `schema_version` is the catalog's version, now `1.1.0` (the catalog was bumped when three settings went live). The contract text says `1.0.0`.
- WordPress core rejects malformed JSON while routing a request, before any plugin code runs. Such a request gets
  `400 rest_invalid_json`. Well-formed JSON with the wrong shape gets `400 lotus_invalid`.
- Error codes the contract does not define: `404 lotus_not_found`; `500 lotus_apply_failed` (the change was undone);
  `503 lotus_busy` with `Retry-After`, returned when another publish holds the lock for more than 10 s;
  `409 lotus_preview_expired`; and `503 lotus_bot_conflict`.
- Statuses the contract does not define: `publishing` and `failed`. Rollback is also allowed from those two (recovery)
  and refused with `409 lotus_conflict` when a published changeset's targets changed since.
- Stricter than the minimum: ops may not carry unknown fields (including `evidence`); block content must follow the
  per-block tag, class, URL and shortcode rules above; `set_post_meta` text must survive `sanitize_text_field` unchanged;
  `upsert_post_blocks` needs revisions; signed requests may not carry query parameters; secrets must be at least 32
  characters and the two secrets must differ. The orchestrator's compiler applies
  the same rules, so anything it stages is accepted here (`pipeline/e2e/` checks both sides against each other).
- kses normalises some markup on save, for example `<img …/>` becomes `<img … />`. After publish, `post_content` can therefore
  differ byte-wise from the hashed `content`. It equals what the preview showed.

## Local environment and tests

```bash
pipeline/wordpress/dev-env.sh up        # WordPress 7.1.4 + SQLite + theme + mu-plugin on http://127.0.0.1:8881
eval "$(pipeline/wordpress/dev-env.sh env)"   # LOTUS_WP_URL and test secrets for clients
pipeline/wordpress/tests/run.sh         # lint, catalog parity, integration tests; non-zero on failure
pipeline/wordpress/dev-env.sh down      # stop the server  (reset = reinstall from cached downloads)
```

`LOTUS_WP_DIR` sets where the environment lives (default `${TMPDIR:-/tmp}/lotus-wp`) and `PORT` sets the port.
`dev-env.sh` takes WordPress core and the SQLite Database Integration plugin from their official GitHub repositories,
pinned to release tags, because `wordpress.org` downloads are blocked in some sandboxes. It downloads wp-cli and checks
it against its SHA-512, then installs the site with WordPress's own `wp_install()` from `dev/install.php`, serves it with
`php -S` through `dev/router.php`, and seeds the pages from the site inventory (`/lunch-menu/` #7, `/weekend-brunch/` #8,
`/desserts/` #9, `/book/` #10) plus post #41, "Autumn Lunch Is Back", which still hard-codes "$10". These are the same IDs
and texts as the orchestrator's fake site, so golden fixtures that cite post IDs replay against either. WordPress's sample
post and page are removed. The theme (this repo) and the plugin are symlinked, so edits take effect without a reinstall.
A dev-only mu-plugin (`dev/no-emoji-cdn.php`) stops WordPress loading emoji images from `s.w.org`, which sandboxed
environments cannot reach. Another (`dev/test-hooks.php`) lets the tests reproduce what real sites do: a plugin that dies
in `save_post`, revisions turned off for a post, and a "REST API requires login" rule. Each is off unless a test
switches it on.

`tests/run.sh` runs the following against that real WordPress:

1. `php -l` on every PHP file.
2. `catalog_parity_test.php`.
3. `test_lotus_api.py` (stdlib only). It signs real requests with `lotus_client.py` and covers:
   - settings and `?rest_route=`;
   - stage, then check the server hash against a locally computed one;
   - preview against the live page (prices, `[lotus_promo]`, meta, block content, headers);
   - publish with a revision, then rollback;
   - the negative cases: bad, stale or replayed signature, unsigned, validation, drift at stage and publish, every JWT failure, bad state, concurrent publishes;
   - eight concurrent copies of one signed request (exactly one accepted), `?id=` and method-override tampering, and signed calls under "REST requires login" hardening;
   - the per-block markup rules, a post open in the editor, revisions off, a content edit that keeps the revision ID, an expired preview, rollback after a newer change, a busy lock (the approval survives) and a fatal error mid-publish (snapshot restored, lock released);
   - `503 lotus_not_configured`, using a second server started without the secret constants;
   - the bot's capabilities, application-password logins, a pre-registered `lotus_bot`, editors' access to changesets, and the audit trail, which it reads through `wp_state.php`.
4. `test_lockdown.py`: an administrator's `update_option`, `add_option` and `delete_option` refused or undone, and audited, also under an upper-case option name; core's `/wp/v2/settings`
   (as an authenticated admin, with a plugin registering the option) leaving it unchanged; break-glass allowed and audited;
   publish and rollback still writing; the integrity check `ok` after publish, `tampered` with the right `diff_keys` after a
   direct SQL `UPDATE`, a signed alert received by a local listener, a forged fingerprint without the HMAC key detected,
   a fingerprint deleted with SQL reported as `tampered` (not `no_baseline`), a pre-seeded "already reported" marker not
   silencing the alert, and every rollback logged;
   XML-RPC answering no methods, no `X-Pingback` header, `/wp/v2/users` hidden from anonymous callers, and administrators
   without plugin/theme file capabilities.
5. A check that the run left no PHP notices from the plugin in `debug.log`.
