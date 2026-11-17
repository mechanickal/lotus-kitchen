# Multi-site architecture: many clients, one pipeline

**Status: design.** Nothing on this page is built yet unless it says so. It builds on the single-site
pipeline in [README.md](README.md), which runs one client (Lotus Kitchen) end to end today.

![Multi-site architecture](diagrams/lotus-multisite.png)

## 1. The goal

The agency runs the pipeline for **many separate clients**. Each client is an independent business with its
own WordPress site, owner, prices, brand and secrets. Many clients can send requests at the same time.

Requirements:

1. **Isolation.** A client can never read, change or influence another client's site, data or prompts, and
   one client's mistake, leak or outage stays inside that client.
2. **One pipeline.** The agents, compiler, risk router and publisher are shared code. Only data and secrets
   differ per client, so a fix or a new safety check reaches every client at once.
3. **Fairness.** A busy client cannot starve the others of the shared model.
4. **Same safety per client.** Every request still goes through risk routing, QA on a preview, the founder's
   approval and the protected publisher, exactly as today.

Out of scope for this round: one owner managing several branch sites with "change it on all branches"
(a client with more than one site fits the model below as several sites under one tenant, but cross-site
requests are not designed here).

## 2. Words used on this page

| Term | Meaning |
|---|---|
| **Tenant** | One client business, e.g. Lotus Kitchen. Owns its sites, people, data and settings. |
| **Site** | One WordPress install with the `lotus/v1` plugin. In this design each tenant has one site. |
| **Founder** | The tenant's owner, the only person who approves changes to their site. |
| **Tenant bundle** | A tenant's knowledge: settings catalog, site inventory, brand kit, past requests, golden set. |
| **Job** | One founder message waiting to be processed for one tenant. |

## 3. Design principles

1. **The tenant comes from who sent the message, never from what it says.** The gateway maps the
   authenticated sender (a WhatsApp number, a dashboard login) to a tenant id. Nothing in the message text,
   and nothing the model says, can choose or change the tenant. "Change the price on Client B's site", sent
   by Client A, is a request about Client A's site.
2. **Shared code, per-tenant everything else.** Each job builds a pipeline for exactly one tenant: that
   tenant's config, secrets, catalog, knowledge, WordPress client and approver. Nothing tenant-specific is
   global.
3. **Isolation is enforced in the data layer, not in prompts.** Database rows carry a tenant id and the
   database refuses rows from other tenants (row-level security). Secrets live under per-tenant paths.
   A prompt saying "only use this client's data" is not a control.
4. **A leaked secret affects one site.** Every site has its own pipeline secret and its own approval
   secret. Approval tokens name the site they are for, and each site checks that.
5. **One change at a time per site, many sites at once.** A site's requests run in order, so drift checks
   and undo stay simple. Different sites run in parallel, limited by the shared model.

## 4. Components

| Component | What it does | Status |
|---|---|---|
| **Gateway** | Authenticates the sender, maps them to a tenant, rate-limits per tenant, turns the message into a job | planned (the CLI stands in today) |
| **Tenant registry** | Source of truth for every tenant: name, site URL, time zone, currency, approvers, staff, autonomy level, model choice, status (active / paused) | planned (one hard-coded tenant today) |
| **Secrets vault** | Per-site pipeline + approval secrets at `tenants/<id>/wp`, rotated per site | planned (one pair from environment variables today) |
| **Job queue** | One first-in-first-out queue per tenant; workers take jobs round-robin across tenants so no client starves | planned |
| **Workers** | Stateless. For each job: load that tenant from the registry, build its pipeline, run the request to the next human wait, save | planned (the pipeline itself is built) |
| **Shared model** | Ollama on one GPU (or Claude). A concurrency limit protects the GPU; per-tenant model choice in the registry | built (one model, no limit yet) |
| **Pipeline** | Agents, compiler, risk router, QA, publisher: unchanged, now always constructed for one tenant | built |
| **Tenant bundles** | Catalog, inventory, brand kit, memory and golden set per tenant. Few-shot examples come only from the same tenant's past requests | built for one tenant (`docs/ai-agency/rag/<tenant>/`) |
| **State store** | Postgres with row-level security on `tenant_id` for change requests, checkpoints, audit, approvals and RAG chunks | planned (SQLite with `tenant_id` today) |
| **Staff dashboard** | One agency board with a lane or label per client; staff see only the clients they are assigned to | planned (Trello projection built, one board) |
| **WordPress sites** | One install per tenant, each with the `lotus/v1` plugin, its own secrets and its own site id | built (per-site already) |

## 5. One request, start to finish

1. A founder sends a message. The **gateway** authenticates them and looks up their tenant in the
   **registry**. Unknown senders and paused tenants are refused here.
2. The message becomes a **job** on that tenant's queue.
3. A **worker** takes the next job, round-robin across tenants, and builds a pipeline for that tenant only:
   its registry entry, its secrets from the **vault**, its **bundle**, and a WordPress client for its site.
4. The pipeline runs exactly as today: intake, context, planner, compiler, risk router, staging, QA on the
   preview. Every row it writes carries the tenant id, and the **state store** rejects any other.
5. The founder gets their preview and approval link. The approval token names the tenant and the site.
6. On approval, the **publisher** checks the token's site against the job's site, and the **site's plugin**
   checks it against its own id, before anything is written.
7. The worker finishes; the next job for that tenant may start.

## 6. What changes in the code

The pipeline needs no new logic. The work is replacing every "there is only one site" assumption:

| Today (single site) | Change |
|---|---|
| `cli.py` builds one pipeline with the hard-coded `DEMO_TENANT` | A `pipeline_for(tenant_id)` factory reads the registry; the CLI gets `--tenant` |
| `config.Secrets.from_env()` reads one secret pair | Look up the pair for the tenant's site in the vault |
| `paths.py` defaults every path to `lotus-kitchen` | Tenant becomes a required argument everywhere |
| `Catalog.load()`, `load_inventory()`, `EpisodicMemory.from_seed()` default to the one tenant | Loaded from the tenant's bundle |
| Approval tokens carry changeset id, hash, approver, expiry, token id | Add `tid` (tenant) and `aud` (site id); verify both |
| `used_approvals` table has no tenant column | Add `tenant_id` |
| WordPress plugin knows its secrets but not its own identity | Add a `LOTUS_SITE_ID` constant; refuse approvals whose `aud` differs |
| `Tenant.prior_request_count` is a constant | Counted from the tenant's own history |
| Trello projector has one list mapping | Per-tenant lane or label from the registry |
| `OllamaProvider` has no concurrency limit | Shared limit (e.g. 1 to 2 calls at once on an 8 GB GPU) |
| `dev-env.sh` runs one site | Already takes `PORT` and `LOTUS_WP_DIR`, so two sites can run side by side for a demo |

Already in place: every change request row has a `tenant_id`, idempotency keys are unique per tenant,
prompts are rendered with the tenant's name and settings, and the WordPress plugin and its tests are
per-site by nature.

## 7. Threats that come with many clients

| Threat | Control |
|---|---|
| A founder asks for a change on someone else's site | The tenant comes from the authenticated sender; the message text cannot select a site |
| An approval link for site A is replayed on site B | Per-site approval secret, plus `aud` checked by the publisher and the plugin |
| One client's data appears in another client's prompt | Bundles and few-shot memory are per tenant; RAG queries are filtered by row-level security, not by the prompt |
| A leaked secret | Affects one site; rotate that site's pair in the vault |
| A busy client slows everyone down | Per-tenant rate limits and round-robin scheduling across tenants |
| One site is down | Its queue pauses behind a per-site circuit breaker; other sites keep working |
| Agency staff see clients they don't handle | Staff are assigned per tenant in the registry; the dashboard filters by assignment |

## 8. Capacity on the current hardware

On the RTX 4060 laptop, `qwen3:4b` takes about 14 seconds per request in fast mode (section 7 of
[HANDOFF.md](../HANDOFF.md)). With one request on the GPU at a time that is roughly 4 requests a minute,
shared across all clients. Founder requests are occasional (a few per client per week), so one GPU covers
many small clients. When it doesn't, add a second Ollama server behind the same concurrency limit, or let
busy tenants use the Claude provider through their registry entry.

## 9. Build order

1. **Tenant registry + per-tenant wiring:** factory, `--tenant` in the CLI, per-tenant secrets and paths,
   a second demo tenant with its own bundle, and two local WordPress sites side by side.
2. **Isolation checks:** `tid` and `aud` in approval tokens, `LOTUS_SITE_ID` in the plugin, tenant id on
   every table, and tests that try cross-tenant access.
3. **Queue and workers:** per-tenant queues, round-robin workers, the shared model limit.
4. **Production pieces:** Postgres with row-level security, the gateway with sender-to-tenant mapping,
   the per-client staff dashboard, and an onboarding script for new clients.
