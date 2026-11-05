# End-to-end: orchestrator + real WordPress

`run_e2e.sh` proves the two halves of the pipeline work together. It starts the local WordPress from
`pipeline/wordpress/dev-env.sh` (WordPress 7.1.4 on SQLite, the Lotus Kitchen theme, the `lotus/v1` mu-plugin)
and runs `e2e.py`, which drives the orchestrator library against it.

```bash
pipeline/e2e/run_e2e.sh               # PASS/FAIL per step, exit 1 on any failure
pipeline/e2e/run_e2e.sh --evidence    # also refreshes docs/ai-agency/evidence/ (screenshots + console log)
PORT=8882 LOTUS_WP_DIR=/tmp/lotus-e2e pipeline/e2e/run_e2e.sh   # another port / directory
```

Requirements: PHP 8.0+ with `pdo_sqlite`, git and Python 3.11+ (stdlib only). `--evidence` also needs Node with
Playwright and Chromium. The model is replaced by the golden fixtures (`FixtureProvider`), so no API key is needed;
everything else is real: core REST search, signed `lotus/v1` calls, the theme's rendering, publish and rollback.
Every scenario rolls back what it publishes. Secrets and preview tokens never appear in the output.

| Scenario | What it shows |
|---|---|
| Baseline | Signed requests work on pretty and `?rest_route=` URLs; the dev seed matches `fake_wp` (same post IDs) |
| g01 (Tier 0) | "change the lunch promo price to $12": FounderPreview; live `$10` while the preview shows `$12` (noindex, no-store); approve → Live `$12`; undo → `$10` |
| g05 (Tier 0) | "closed this sunday": `closure` + `closure_until` 2026-11-08; notice on home and footer; publish, roll back |
| closure_until | On the real theme: the last day is shown (inclusive), the day after is hidden, empty never expires |
| g12 (Tier 1) | Three `set_post_meta` ops (risk 30): preview vs live meta descriptions per page; publish; roll back |
| Drift | The price changes after the preview: publish is `409 lotus_conflict`, nothing applied; the orchestrator re-plans from the new value |
| Attacks | Unsigned, wrong secret, body swapped after signing, stale timestamp, replayed nonce, `promo_lunch = "abc"`, `javascript:` CTA and link, five tampered approvals (other hash, other changeset, wrong key, expired, `alg: none`), approval replay, bad states, unknown ids, made-up preview token |
| Canonical JSON | Non-ASCII and `/` values hash identically in PHP and Python |
| CLI | `python -m lotus_pipeline demo --case g10 --wp <site> --approve`, then `rollback` |

## Mismatches this run found, and the fixes

Found by sending the same 85 requests to the real plugin and to the orchestrator's `fake_wp`, and by these scenarios:

1. **`base_rev` disagreed when a post had an autosave.** The orchestrator reads `base_rev` from core REST
   (`_links.predecessor-version`, autosaves included); the plugin excluded autosaves, so every block edit of a post
   someone had open in the editor was a 409. The plugin now uses core's own `wp_get_latest_revision_id_and_total_count()`.
2. **The plugin was stricter than the orchestrator** in three places, so a change could compile and then be refused
   by WordPress: meta descriptions that `sanitize_text_field` rewrites (repeated or edge spaces, `%xx`), any `<` or `>`
   in plain-text values, and `<style>` elements in blocks. The orchestrator's compiler and `fake_wp` now apply the same rules.
3. **The orchestrator was stricter than the plugin** for `javascript:` URLs and the `style` block attribute in blocks.
   The plugin now rejects both too (kses would otherwise rewrite the markup, so the stored content differed from the approved hash).
4. **QA checks misread real pages.** `esc_attr()` writes `'` as `&#039;`, so a meta description with an apostrophe failed
   the preview and smoke checks; a new price equal to another price on the page (lunch `$14` = brunch `$14`) looked like a
   leak. Checks now parse the meta tag, collapse whitespace, and test "live unchanged" against the live settings.
5. **The dev seed did not match `fake_wp`**, so fixtures citing post IDs (g12: pages 7, 8, 9) targeted the wrong pages
   on a real site. The dev install now seeds the same IDs, slugs, titles and meta, and the baseline step checks it.
6. Smaller: `fake_wp` reported `schema_version` 1.0.0 (the plugin reports the catalog's 1.1.0), sent 409s without
   `data.errors`, and spent an approval `jti` at a different point from the plugin (both now spend it only when the
   change is about to be applied, so a busy lock, a conflict or an expired preview leaves the approval usable). The CLI treated a real
   site as a brand-new tenant (+20 risk) while the fake site was an established one; both now use the same demo tenant.
