# Lotus Pipeline: WordPress side (`lotus/v1` mu-plugin)

The Lotus Kitchen theme says its prices, hours, hero and CTA are *"validated settings that only the
signed Lotus pipeline can change"*. This mu-plugin is that pipeline's WordPress end, as specified in
[§2.6 of the architecture](../../docs/ai-agency/README.md#26-wordpress-side-contract-lotusv1-mu-plugin):

- **Signed API.** Every call is HMAC-signed by the orchestrator and runs as `lotus_bot`, a user that can edit content and nothing else.
- **Typed changes only.** The API accepts three op types, validated against the same
  [settings catalog](../../docs/ai-agency/rag/lotus-kitchen/settings-catalog.json) the agents use, plus a Gutenberg block allow-list.
- **Preview on the live site.** A staged changeset renders behind a 24 h preview token, through the theme's real templates.
- **Hash-bound publishing.** Publishing needs a founder approval JWT bound to the changeset's SHA-256. It snapshots what it
  overwrites, writes native post revisions, and can be rolled back.

No AI runs here. The plugin is deterministic code that checks everything the orchestrator sends.

## Install

Requires WordPress 6.2+ and PHP 8.0+. WordPress only auto-loads files directly inside `mu-plugins/`, so copy the directory and its loader:

```bash
cp -R pipeline/wordpress/lotus-pipeline            wp-content/mu-plugins/
cp    pipeline/wordpress/lotus-pipeline-loader.php wp-content/mu-plugins/
```

Add two different secrets to `wp-config.php`, each at least 32 characters (generate with `php -r 'echo bin2hex(random_bytes(32));'`):

```php
define('LOTUS_PIPELINE_SECRET', '…'); // HMAC key for API requests: held by the orchestrator
define('LOTUS_APPROVAL_SECRET', '…'); // HS256 key for founder approvals: held by the approval service
```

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
or a signature mismatch (compared with `hash_equals`).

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

### Endpoints

| Method and route | Success | Errors |
|---|---|---|
| `GET /settings` | `200 {"schema_version","settings":{key: string}}` | |
| `POST /changesets` `{"cr_id","ops":[1..20]}` | `201 {"id":"cs_<12 hex>","sha256","status":"staged","preview_token","preview_url","expires_at"}` | `400 lotus_invalid` with `data.errors[] = {op_index, field, reason}` (`op_index` is -1 for request-level errors), `409 lotus_conflict` |
| `GET /changesets/{id}` | `200 {"id","cr_id","sha256","status","ops","created_at","published_at"}` | `404 lotus_not_found` |
| `POST /changesets/{id}/publish` `{"approval_token"}` | `200 {"id","status":"published","applied_at"}` | `403 lotus_approval_invalid`, `403 lotus_approval_replay`, `409 lotus_bad_state`, `409 lotus_conflict` (nothing applied) |
| `POST /changesets/{id}/rollback` | `200 {"id","status":"rolled_back"}` | `409 lotus_bad_state` unless the changeset is published |

**Approval JWT.** The header must be `{"alg":"HS256","typ":"JWT"}`; no other algorithm is accepted. The token is
base64url without padding and signed with `LOTUS_APPROVAL_SECRET`. Its claims are `{cs, cs_sha256, sub, exp, jti}`.
`cs` and `cs_sha256` must match the changeset, `exp` must be in the future, and each `jti` works once. The audit trail
records the founder as `founder:<sub>`.

**Preview.** Any front-end URL with `?lotus_preview=<token>` renders the staged values while the changeset is staged,
for up to 24 h. Settings come through `pre_option_lotus_settings_live`, the meta description through
`get_post_metadata`, and post content through `the_content`. These responses carry `X-Robots-Tag: noindex`,
`Cache-Control: no-store`, `Referrer-Policy: no-referrer` and a robots `noindex` meta tag. An unknown, expired or
already-published token renders the normal page, so the response gives away nothing about the token.

**Storage.** Changesets live in a non-public `lotus_changeset` post type with protected meta. The database stores only the
preview token's SHA-256. Every state change appends an audit row `{at, actor, action, detail}`:
`staged`, `published`, `publish_conflict`, `publish_failed`, `rolled_back` or `rollback_failed`.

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
`core/list-item`, `core/quote`, `core/image`, `core/shortcode` and `core/separator`. Nested blocks are checked too. The
content is rejected if it has HTML outside blocks, `<script>` or `<style>`, `on*` attributes, `style` attributes, a
`style` block attribute (block supports turn it into inline CSS), or a URL attribute (`href`, `src`, ...) whose protocol
kses would strip, such as `javascript:` or `data:` (entity-encoded forms included).

## Security model

| Threat | Control |
|---|---|
| Forged or altered API calls | HMAC over method, route, timestamp, nonce and body hash. Nonces are single use, and a nonce is only spent once the signature checks out, so forged requests cannot burn real ones. |
| Replayed calls | ±300 s timestamp window plus a 600 s nonce memory (transients, or an atomic `wp_cache_add` with a persistent object cache) |
| A compromised orchestrator | It still cannot publish without a founder JWT signed with a different secret and bound to the exact changeset hash. Server-side validation means it cannot write `javascript:` URLs, `promo_lunch = abc`, HTML settings or script blocks either. |
| Approve one thing, publish another | The JWT is bound to the hash of the ops. The preview renders content through the same kses filter that `wp_update_post` applies for `lotus_bot`, so what the founder previews is what gets stored. |
| Excessive privilege | Requests run as `lotus_bot`, whose role has 7 edit capabilities and no `manage_options`, `unfiltered_html`, `publish_*`, `install_*` or `edit_theme_options`. The role and user are reset on every request if anyone widened them. Password and application-password logins are refused for the bot. |
| Lost updates and races | `from`/`base_rev` are checked at stage and again at publish. Publish and rollback hold a site-wide lock (an atomic `INSERT IGNORE`, like core's `WP_Upgrader::create_lock()`) and re-read settings once they hold it. |
| Leaky previews | The preview token is 256-bit, stored only as a hash, valid only while staged and for 24 h, and served with noindex, no-store and no-referrer |
| Bad publish | Snapshot first. If applying fails, the snapshot is restored automatically and the changeset stays staged. Rollback restores the snapshot byte for byte, without kses, because those bytes were already stored. Every publish writes a native WordPress revision. |

## Behaviour beyond the written contract

These choices fill gaps in the contract or tighten it. The orchestrator team should know about them:

- `schema_version` is the catalog's version, now `1.1.0` (the catalog was bumped when three settings went live). The contract text says `1.0.0`.
- WordPress core rejects malformed JSON while routing a request, before any plugin code runs. Such a request gets
  `400 rest_invalid_json`. Well-formed JSON with the wrong shape gets `400 lotus_invalid`.
- Error codes the contract does not define: `404 lotus_not_found`; `500 lotus_apply_failed` (the change was undone);
  and `503 lotus_busy`, returned when another publish holds the lock for more than 10 s.
- Stricter than the minimum: ops may not carry unknown fields (including `evidence`); `<style>` elements, `style` block
  attributes and `javascript:`/`data:` URLs in blocks are rejected; `set_post_meta` text must survive `sanitize_text_field`
  unchanged; secrets must be at least 32 characters and the two secrets must differ. The orchestrator's compiler applies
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
environments cannot reach.

`tests/run.sh` runs the following against that real WordPress:

1. `php -l` on every PHP file.
2. `catalog_parity_test.php`.
3. `test_lotus_api.py` (stdlib only). It signs real requests with `lotus_client.py` and covers:
   - settings and `?rest_route=`;
   - stage, then check the server hash against a locally computed one;
   - preview against the live page (prices, `[lotus_promo]`, meta, block content, headers);
   - publish with a revision, then rollback;
   - the negative cases: bad, stale or replayed signature, unsigned, validation, drift at stage and publish, every JWT failure, bad state, concurrent publishes;
   - `503 lotus_not_configured`, using a second server started without the secret constants;
   - the bot's capabilities, and the audit trail, which it reads through `wp_state.php`.
4. A check that the run left no PHP notices from the plugin in `debug.log`.
