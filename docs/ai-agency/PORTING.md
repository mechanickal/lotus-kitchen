# Porting guide: bringing clients and features onto the multi-tenant pipeline

Branch `food-court` builds the multi-tenant core from [MULTI-SITE.md](MULTI-SITE.md): many separate
client sites, one shared pipeline. This page is for whoever builds on top of it:

- **Part A, the port-in contract:** what the porting-in feature must produce for a client (new, or
  migrated from somewhere else) before the pipeline will run them.
- **Part B, porting features:** the rules any code merged into this branch must follow, so that no
  feature quietly turns the pipeline back into a single-site one.
- **Part C, what is still open:** the remaining pieces, each a feature-sized task.

## Part A: the port-in contract

A client is ready when **three things** exist and `tenants check` passes.

### 1. A registry entry

One item in `docs/ai-agency/tenants.json` (or the file `$LOTUS_TENANT_REGISTRY` names). No secrets go here.

```json
{
  "tenant_id": "banh-mi-bros",
  "name": "Banh Mi Bros",
  "status": "active",
  "site": { "url": "https://banhmibros.com.au", "site_id": "banh-mi-bros" },
  "currency": "AUD",
  "timezone": "Australia/Melbourne",
  "locale": "en-AU",
  "gateway_url": "https://go.lotus-pipeline.example/t/banh-mi-bros",
  "approver": "owner",
  "senders": [{ "channel": "whatsapp", "id": "+61 400 000 003", "person": "owner" }],
  "staff": ["staff-ben"],
  "model": { "provider": "ollama", "model": "qwen3:4b" },
  "board_label": "Banh Mi Bros",
  "prior_request_count": 0,
  "rate_per_hour": 30
}
```

| Field | Rule |
|---|---|
| `tenant_id`, `site.site_id` | Lowercase slug (`a-z`, `0-9`, `-`), unique across all tenants. `site_id` goes in the site's wp-config as `LOTUS_SITE_ID`. |
| `site.url` | `https://`, unique across tenants. Plain `http://` only on `127.0.0.1`/`localhost` for dev. |
| `timezone`, `currency`, `locale` | A real IANA zone, a 3-letter ISO currency code, and a locale for the notifier. |
| `gateway_url` | The tenant's own link base (`.../t/<tenant_id>`), used in Approve and Change buttons. |
| `approver` | The person whose approval publishes. Must have at least one sender, or nobody could approve. |
| `senders` | Authenticated identities that speak for this tenant. A `(channel, id)` pair can belong to **one tenant only**. Phone numbers compare by digits, logins case-insensitively. |
| `staff` | Agency board member ids assigned to this client. Only they can approve or cancel this client's escalations. |
| `status` | `active` or `paused`. A paused tenant gets no pipeline and the gateway refuses its messages. |
| `prior_request_count` | Requests handled before the move, for a **migrated** client. The risk router gives the first 10 requests extra scrutiny; a migrated client with history can skip that. Use `0` for a brand-new client. |
| `model` | `ollama` or `anthropic`, plus an optional model tag. All Ollama tenants share one GPU gate. |

### 2. A tenant bundle

A folder `docs/ai-agency/rag/<tenant_id>/`:

| File | Required | What it is |
|---|---|---|
| `settings-catalog.json` | yes | Tier 0 settings and their rules. `"tenant"` must equal the tenant id. Every default must pass its own rules. |
| `site-inventory.json` | yes | Routes and regions, and which tier each region is. `"tenant"` must equal the tenant id. |
| `brand-voice.md` | yes | The brand kit the QA judge checks copy against. Must not be empty. |
| `episodic-seed.jsonl` | yes, may be empty | The client's own past approved requests, used as few-shot examples. Each line must be a valid intake answer (see `pho-sho/` for the shape). **For a migration this is the most valuable thing to port:** real past requests make intake much better from day one. |
| `golden-requests.jsonl` | no | The client's eval set. Without it the client has no regression gate yet. |

Few-shot examples, catalogs and brand kits are never shared between tenants. A file naming another tenant is refused on load.

### 3. A secrets pair, and the site's wp-config

Each site gets its **own** pipeline secret and its **own** approval secret (each at least 32 characters,
and different from each other). A pair shared with another tenant is refused.

- File vault: `<vault>/<tenant_id>/wp.json` = `{"pipeline": "...", "approval": "..."}`, mode `600`
  (`FileVault.store()` writes it that way).
- Or environment: `LOTUS_<TENANT>_PIPELINE_SECRET` and `LOTUS_<TENANT>_APPROVAL_SECRET`, with the tenant
  id upper-cased and `-` → `_` (e.g. `LOTUS_BANH_MI_BROS_PIPELINE_SECRET`).

The client's WordPress needs the `lotus/v1` plugin (`pipeline/wordpress/`) and, in `wp-config.php`:

```php
define('LOTUS_PIPELINE_SECRET', '...');   // same as the vault's "pipeline"
define('LOTUS_APPROVAL_SECRET', '...');   // same as the vault's "approval"
define('LOTUS_SITE_ID', 'banh-mi-bros');  // = site.site_id; approvals for any other site are refused
```

### Checking a port

```bash
python -m lotus_pipeline tenants check banh-mi-bros --vault /path/to/vault
```

```bash
python -m lotus_pipeline tenants check banh-mi-bros --vault /path/to/vault --site
```

The first command checks the registry entry, the bundle and the secrets. The second also makes a
signed read of the live site. The check lists **every** problem at once, so a port can be fixed in one
pass. From code, call `lotus_pipeline.tenancy.check_port_in(entry_dict, registry=..., bundle_dir=..., vault=...)`.
It takes a raw registry item, so the porting feature can validate a client **before** writing it into
the registry. That includes the cross-tenant rules: no shared site, URL or sender.

### Trying a ported client without touching the real site

```bash
python -m lotus_pipeline demo "change the lunch promo price to \$12" --case g01 --tenant banh-mi-bros --brief
```

That runs the client on an in-process fake site with their own catalog, brand kit and few-shot memory.
To run two real local WordPress sites side by side (e.g. Lotus Kitchen and a migrated site):

```bash
PORT=8891 LOTUS_WP_DIR=/tmp/banhmi-wp LOTUS_SITE_ID=banh-mi-bros pipeline/wordpress/dev-env.sh up
```

## Part B: rules for porting features onto this branch

1. **Always say which tenant.** No function that reads tenant data may default to one.
   `paths.*_path(tenant)`, `Catalog.load(tenant=...)`, `load_inventory(tenant=...)` and
   `EpisodicMemory.from_seed(tenant=...)` all require it. `Tenant()` with no arguments is the Lotus
   Kitchen *test* profile; production code gets tenants from the registry.
2. **Build pipelines with the factory.** `PipelineFactory.pipeline_for(tenant_id)` is the only production
   way to build a `Pipeline`. It wires that tenant's secrets, bundle, site client, model and a scoped store.
3. **The tenant comes from the authenticated sender or the tenant's own link.** Never from message text,
   model output, a Trello card's text or a request body. New channels go through `Gateway`.
4. **Data goes through a scoped store.** `store.for_tenant(tid)` filters every read and refuses every
   write for another tenant. Another tenant's change request reads as *missing* (`KeyError`), the same
   way a row-level-security filter hides it. New tables need a `tenant_id` column and, if they reference
   a change request, a trigger like `audit_same_tenant` in `state.py`.
5. **Nothing tenant-specific is global or cached across tenants.** Caches are keyed by tenant (see
   `PipelineFactory.bundle`). Module-level state is shared by every client.
6. **Bearer secrets are never persisted.** Approval tokens travel in memory only. The job queue keeps them
   as `transient` values and stores only their SHA-256. Keep it that way for anything new that acts like
   a password.
7. **Approvals name their tenant and site.** Tokens carry `tid` and `aud`. Anything that mints or checks
   approvals passes both.
8. **One job at a time per tenant.** Work that changes a site goes through the job queue, which
   serialises each tenant and round-robins across tenants. Don't call a pipeline from a request handler
   directly.
9. **Write the cross-tenant test.** A feature that touches tenant data needs at least one test in which
   tenant B tries to use it on tenant A's data. `tests/test_multitenant.py` has the `world` fixture for
   that: two tenants, two fake sites, one shared store, a queue, a worker and a gateway.

## Part C: open items (feature-sized)

| Item | Where it plugs in | Notes |
|---|---|---|
| **Porting-in feature** (yours) | produces Part A's three artefacts | Validate with `check_port_in` before writing. For migrations, map the old site's editable fields onto the theme's settings catalog and convert its past requests into `episodic-seed.jsonl`. |
| HTTP gateway | wraps `tenancy.Gateway` | WhatsApp webhook (verify the provider's signature, then `gateway.message(...)`), `/t/<tenant>/approve/<cr>` and `/t/<tenant>/change/<cr>` routes, `Outgoing` delivery back to the founder. |
| Worker service | runs `Worker.drain()` / `run_pool` | Plus a timer that calls `gateway.tick()` (expiry housekeeping) and `queue.requeue_stale(...)`. |
| Postgres + row-level security | replaces SQLite in `state.Store` and `tenancy.JobQueue` | Same `tenant_id` columns; `for_tenant` becomes `SET app.tenant_id` plus RLS policies. The SQLite triggers show which rules to keep. |
| Staff dashboard | reads `registry.records()` | Staff see only tenants whose `staff` lists them. The Trello projector already labels cards per tenant (`label_ids`). |
| Trello webhook routing | `StaffCommandChannel` then `Gateway.staff_command` | Build the channel with the union of all tenants' staff; the gateway and the pipeline then check the member against the card's own tenant. |
| Per-tenant golden sets | `evals/runner.py` | The runner still evaluates the Lotus Kitchen golden set only (`GOLDEN_TENANT`). |
| Currency-aware number parsing | `intents.py` `_NUMBER_TEXT` | Recognises `$`, `S$` and `SGD`. Fine for AUD prices written as `$15`; add the codes a ported client actually uses. |
| Prompt examples | `docs/ai-agency/prompts/a0-intake.md`, `a3-content.md` | Examples mention SGD and Lotus Kitchen. The tenant's own name, currency and settings are already filled in at run time; the static examples could be made neutral. |
| Model gate across processes | `tenancy.limits.ModelGate` | It is per process. Several worker processes on one GPU need a shared limit (e.g. a Postgres advisory lock or Redis). |
