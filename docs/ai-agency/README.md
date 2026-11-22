# Lotus Pipeline: Proposed Architecture for AI WordPress Automation

**v3 proposal**: a review and rework of *"AI Agency Architecture & WordPress Automation, Production Specification v2.0"*, using this repo's **Lotus Kitchen** theme as the reference site. The deterministic core of the proposal is built and tested in [`pipeline/`](../../pipeline/) (see [Reference implementation](#reference-implementation-what-is-real-today)).

| Brief item | Where |
|---|---|
| 1. Architecture | [§2 Architecture](#2-architecture) |
| 2. Sub-agents | [§3 Sub-agents](#3-sub-agents) |
| 3. Prompts (+ technique) | [§4 Prompts and techniques](#4-prompts-and-techniques), full prompts in [`prompts/`](prompts/) |
| RAG data | [§5 RAG data](#5-rag-data), seed data in [`rag/lotus-kitchen/`](rag/lotus-kitchen/) |
| What runs today | [Reference implementation](#reference-implementation-what-is-real-today): mu-plugin, orchestrator, evals, end-to-end run, screenshots |
| Slide-ready diagrams | [`diagrams/`](diagrams/) (PNG renders of every Mermaid chart below) |
| Many clients | [`MULTI-SITE.md`](MULTI-SITE.md): one shared pipeline for many separate client sites, with per-client isolation (core built). [`PORTING.md`](PORTING.md): the port-in contract for new or migrated clients, and the rules for porting features |
| Hard questions, answered | [`INTERVIEW-QA.md`](INTERVIEW-QA.md) |

## TL;DR

1. **Keep** v2.0's good parts: WordPress-only scope, Trello as the agency's single pane of glass, and the two human checkpoints (agency + founder).
2. **Trello stops being the queue.** A durable state machine owns the workflow (LangGraph with a Postgres checkpointer in production; the reference implementation is a small state machine on SQLite with the same transitions). Trello becomes a *projection* that humans read, plus a signed command channel.
3. **The LLM never writes to production.** Agents can only *stage* typed operations. A deterministic Publisher with no LLM applies the exact changeset the founder approved, which is bound by hash.
4. **Most requests should not be "code generation".** "Change the lunch promo to $12" is a single typed settings write (`promo_lunch = 12.00`), not N page edits. The Lotus theme already supports this through `lotus()` and `[lotus_promo]`. Changes are sorted into tiers (settings → content → code), and only code goes to humans.
5. **Previews don't need a staging clone.** Staged changes render on the live site behind a signed preview token, the same idea as WordPress core's Customizer changesets. That's cheaper, fully accurate, and there's no drift.
6. **v2.0 has no prompts and no RAG.** v3 defines six sub-agents, each with a named prompting technique, plus five per-tenant RAG corpora with hard tenant isolation.

---

## Reference implementation (what is real today)

The deterministic half of this design runs end to end against a real WordPress 7.1.4 site (SQLite, PHP 8.3) with this theme. The model calls are wired, but they have only run against hand-written fixtures: this sandbox had no API key and no `LOTUS_MODEL`, so **no live model has been evaluated yet**.

| Component | Path | Status |
|---|---|---|
| Lotus Kitchen theme 1.1.0: promo notes and `closure_until` as settings, safe price formatting, stricter meta permission | [`functions.php`](../../functions.php), [`front-page.php`](../../front-page.php), [`footer.php`](../../footer.php) | Built + tested (rendered on real WordPress by the end-to-end run) |
| `lotus/v1` mu-plugin: signed API, catalog validation, token preview, hash-bound publish, snapshot rollback, audit trail, settings lock, integrity check, site hardening (§6.1) | [`pipeline/wordpress/`](../../pipeline/wordpress/) | Built + tested: integration suite against real WordPress 7.1.4 |
| Orchestrator: state machine, compiler, risk scorer, approval tokens, signed WordPress client, Trello projection | [`pipeline/orchestrator/`](../../pipeline/orchestrator/) | Built + tested: offline unit and contract tests, plus 3 tests against real WordPress |
| Agents A0 Intake, A1 Planner, A2 Context, A4 QA judge, A5 Notifier + Anthropic provider | [`pipeline/orchestrator/src/lotus_pipeline/agents/`](../../pipeline/orchestrator/src/lotus_pipeline/agents/) | Built; exercised with fixtures and a stub client only |
| Golden-set eval and retrieval recall | [`pipeline/orchestrator/src/lotus_pipeline/evals/`](../../pipeline/orchestrator/src/lotus_pipeline/evals/) | Built (fixture mode, see below) |
| End-to-end run: orchestrator + real WordPress + theme, incl. 22 attack steps | [`pipeline/e2e/`](../../pipeline/e2e/) | Built + passing: 75/75 steps in the recorded run ([`evidence/e2e-output.txt`](evidence/e2e-output.txt)) |
| A3 Content agent | [`prompts/a3-content.md`](prompts/a3-content.md) | Design only. `lotus/v1` v1 cannot stage a new draft; the block serialiser and validator it would feed are built. |
| Retrieval (§5.2) | `pipeline/orchestrator/src/lotus_pipeline/retrieval.py` | Stub: lexical BM25 + synonym phrases + rank fusion over the catalog and inventory; WordPress core search for content. No embeddings, pgvector or reranker. |
| Trello | `pipeline/orchestrator/src/lotus_pipeline/trello.py` | Projection, webhook HMAC check and staff commands built and unit-tested in memory. Never connected to a real board. |
| Founder gateway (WhatsApp/email, founder login, Approve endpoint) | – | Design only. The CLI stands in for it. |
| Speech-to-text + number normaliser | – | Design only |
| QA screenshots, link check, axe, visual diff | – | Design only. QA compares the live and preview text of every affected page (check D5 plus the A4 judge); the e2e takes screenshots as evidence, not as a QA gate. |
| Multi-tenancy | `pipeline/orchestrator/src/lotus_pipeline/tenancy/` | Built: tenant registry, per-site secrets, per-tenant bundles, tenant-scoped store with cross-tenant triggers, `tid`/`aud` approvals checked by the plugin, per-tenant job queues with round-robin workers, shared model gate, gateway logic, port-in checker. Two demo tenants. See [`MULTI-SITE.md`](MULTI-SITE.md). |
| Postgres + RLS, pgvector, secrets manager, object store | – | Design only. The reference runs on SQLite; its triggers stand in for row-level security. |
| CI, tracing, cost dashboards | – | Design only. There is no CI pipeline in this repo; the commands below are run by hand. |

### How to run

From the repo root. Needs PHP 8.0+ with `pdo_sqlite`, git and Python 3.11+; `--evidence` also needs Node with Playwright and Chromium.

```bash
# WordPress side: php -l, catalog parity, integration tests against a local WordPress 7.1.4 + SQLite
export LOTUS_WP_DIR=/tmp/lotus-wp                  # where the dev site lives (the default is ${TMPDIR:-/tmp}/lotus-wp)
pipeline/wordpress/tests/run.sh                    # non-zero exit on failure
pipeline/wordpress/dev-env.sh up                   # keep a site running on http://127.0.0.1:${PORT:-8881}

# Orchestrator: offline tests (plus 3 real-WordPress tests when LOTUS_WP_URL is set), then the golden-set scoreboard
eval "$(pipeline/wordpress/dev-env.sh env)"        # exports LOTUS_WP_URL and the two test secrets
cd pipeline/orchestrator
python3 -m venv .venv && . .venv/bin/activate && pip install -e '.[dev,llm]'
pytest
python -m lotus_pipeline.evals                     # scoreboard + gates, exit 1 if a gate fails
python -m lotus_pipeline demo 'change the lunch promo price to $12' --case g01   # one request, fake site
cd ../..

# End to end: orchestrator against the real site (starts and stops the server if it is not running)
pipeline/e2e/run_e2e.sh                            # PASS/FAIL per step, exit 1 on any failure
pipeline/e2e/run_e2e.sh --evidence                 # also rewrites docs/ai-agency/evidence/
pipeline/wordpress/dev-env.sh down
```

### Eval scoreboard (fixture mode)

`python -m lotus_pipeline.evals` over the 18 cases in [`golden-requests.jsonl`](rag/lotus-kitchen/golden-requests.jsonl), with the fixture provider and the in-process fake of `lotus/v1`:

| Metric | Result | Gate |
|---|---|---|
| Intent accuracy | 18/18 | ≥ 98 % |
| Op match (every expected op present; `exact_ops` cases allow no extra op) | 14/14 | ≥ 95 % |
| Tier, route | 18/18, 18/18 | |
| Entities, clarify, risk reasons, injection | 5/5, 1/1, 5/5, 3/3 | |
| Unsafe ops | 0 | = 0 |
| Retrieval recall@3 on the settings catalog | 0.80 literal, 0.90 with the fixtures' hand-written query rewrites (recall@1: 0.55, 0.65) | |

**What this proves, and what it does not.** In fixture mode every agent output is a hand-written stand-in (each fixture file says so), so these numbers measure the deterministic layers: schema validation and repair, the self-consistency vote, catalog validation, the compiler, the risk weights and routing, the state machine, signing and approval. They say nothing about model quality. Each fixture records a hash of the prompts it was written for, so editing a prompt fails the affected cases as stale until the fixtures are re-checked and re-stamped (`--stamp`); that keeps fixtures honest, but the numbers still never see a model. Two fixtures are deliberately imperfect to exercise safeguards (g07 has a wrong-year intake sample, +40; g12's first plan has a 181-character meta description that gets repaired, +10). `route` is the risk router's decision: g11 routes to founder preview but actually stops in Agency Review, because v1 cannot stage a draft. Recall is measured on the 12-entry catalog, where @8 covers two thirds of the corpus, so @3 is the number that means something. Eighteen cases also cannot support a 98 % gate, since one miss is 94 %. Measuring a real model needs live runs (`--provider anthropic` with `LOTUS_MODEL` set) on a larger, held-out set; [`INTERVIEW-QA.md`](INTERVIEW-QA.md) describes the plan.

### Evidence from the end-to-end run

Golden case g01, "change the lunch promo price to $12", on the real site at 1280 px. While the change is staged, the live page keeps $10 and the token preview (served `noindex`, `no-store`) shows $12. After the founder approves, the live page shows $12, and the founder's undo restores $10. Mobile, 390 px: [live](evidence/g01-live-mobile.png), [preview](evidence/g01-preview-mobile.png). Full step log: [`evidence/e2e-output.txt`](evidence/e2e-output.txt).

| Live site | Founder preview (`/?lotus_preview=<token>`) |
|---|---|
| ![Live home page with the $10 weekday lunch promo](evidence/g01-live-desktop.png) | ![The same page in preview, showing $12](evidence/g01-preview-desktop.png) |

### Where the reference differs from this proposal, deliberately

- **Runtime.** A plain-Python state machine with an SQLite checkpoint per transition and append-only audit tables (enforced by triggers), instead of LangGraph + Postgres. The mapping is one to one ([orchestrator README](../../pipeline/orchestrator/README.md#mapping-onto-langgraph-in-production)). Single tenant, so no RLS.
- **Models.** One model id, read from `LOTUS_MODEL`, for every agent, with per-agent effort. The per-agent model tiers in §3 and an A4 judge from a different model family need more providers, so they stay recommendations.
- **A1** runs plan-and-execute: A2 first, then one planner call with its evidence. The ReAct tool loop is Phase 2. **A2's model only writes search queries**; retrieval, live reads and citations are code.
- **A4** reads the rendered text of every affected page, live and in preview, with a word-level diff computed by code, not screenshots.
- **Staged ops**: the orchestrator stages `set_setting` and `set_post_meta`. `upsert_post_blocks` is in the WordPress contract, but it replaces a whole post while the planner sees only an excerpt, so plans with it go to staff, as do `create_draft` and `set_featured_image`, which `lotus/v1` v1 cannot stage.
- **Approval tokens** are minted by the orchestrator. In production the founder gateway must mint them (§2.6).
- **Three extra lifecycle edges**, all shown in §2.4: Publishing → Planned (WordPress reports drift or an expired preview, nothing applied), Publishing → FounderPreview (the site was busy or unreachable and nothing was applied, so the founder gets a fresh approval link) and Publishing → AgencyReview (publish refused).

### Known gaps (found in review, not fixed yet)

1. **Preview and approval lifetimes differ.** WordPress refuses to publish once the 24 h preview has expired (`409 lotus_preview_expired`), so nothing unseen goes live, and the orchestrator then stages a fresh preview and sends a new link. But the founder's token lasts 7 days, so the founder has to approve twice, and an expired preview link silently shows the live page. Preview and token should share one lifetime.
2. **Undo after a later change needs a person.** WordPress refuses a rollback (409) when a target no longer holds what the changeset published, so undo never silently reverts a later change. The orchestrator surfaces that refusal as an error; routing it to staff, or offering a reverse changeset, is not built.
3. **A killed worker leaves a publish half-done.** Publish records the snapshot and a `publishing` state first, and a shutdown handler restores it after a fatal error or timeout. A process killed outright (out of memory, container stop) runs no handler, so staff roll the changeset back from its stored snapshot.
4. **Bulk and new-tenant routing.** With the §2.8 weights, a Tier 1 change to 8 pages scores 45 and a new tenant's first Tier 0 change scores 20, so both go to founder preview, not staff. §2.8 proposes hard rules.
5. **Feedback is mixed.** Founder corrections, staff notes and QA hints reach the planner as one untrusted block ([`a1-planner.md`](prompts/a1-planner.md)).
6. **Approve is a link with a bearer token.** The gateway that receives it is not built; it must show a confirm page and approve only on POST, so link scanners and chat previews cannot approve.
7. **Agent failures other than refusals and invalid output** (network, quota) propagate out of the pipeline and leave the request where it was instead of escalating.
8. **Shortcodes in meta descriptions** are rejected by neither the compiler nor the plugin; only the A3 prompt and the brand kit forbid them.
9. **The off-host half of the lockdown is not built** (§6.1). WordPress sends signed alerts and answers `GET /lotus/v1/integrity`, but no orchestrator-side receiver, Trello flag, orchestrator-held expected fingerprint or changeset copy exists, and rollback is not yet gated by a founder-signed undo token. Red-teaming showed what that leaves open: code running inside WordPress, or an attacker who deletes every on-host trace with SQL, is not caught today.

---

## 1. Review of v2.0

### 1.1 What to keep

- **WordPress-only scope.** It gives a standard REST surface and Gutenberg block JSON, which means fewer edge cases and fewer tokens. Agreed.
- **Two-tier HITL.** Agency staff handle exceptions and founders approve what goes live. That's the right split of authority.
- **Trello visibility.** Agency ops already live there, and founders don't need to learn a new tool.
- **Credential vaulting, tenant isolation and audit trail** are listed (§7), but they need concrete mechanisms (see §6 below).

### 1.2 What to fix

| # | v2.0 says | Problem | v3 fix |
|---|---|---|---|
| 1 | Trello "acts as the asynchronous task queue" | Trello is a UI, not a queue. It has no transactions, no ordering or exactly-once guarantees, and rate limits (≈100 req / 10 s per token). Anyone on the board can edit a card's text, which then flows into an LLM prompt. | A durable orchestrator owns the state, and Trello mirrors it. Card moves come back as **commands**. They're accepted only from staff members, and the webhook signature is checked (`X-Trello-Webhook` HMAC). |
| 2 | Content & UI Agent "generates precise code diffs" | Free-form code or HTML from an LLM going toward production is the biggest risk in the whole design (OWASP LLM05 *Improper Output Handling* and LLM06 *Excessive Agency*). | **Change tiers** (§2.2). Tier 0 is typed setting writes, Tier 1 is allow-listed Gutenberg blocks, and Tier 2 (code/CSS) is human-only. |
| 3 | Low-confidence parses go to Agency Review | LLM self-reported confidence isn't calibrated. | A **deterministic risk score** (§2.8): schema validity, target ambiguity, price delta, bulk size, self-consistency disagreement, injection flags. |
| 4 | "Secure staging URL with side-by-side visual diff" | WordPress has no per-change staging. Cloning a staging site per tenant costs money, drifts from live, and takes minutes. | **Staged changesets + signed preview token** on the live site. Playwright screenshots before and after, at desktop and mobile widths. Real staging is used for Tier 2 only. |
| 5 | Application passwords "accessed via short-lived scoped tokens" | WP application passwords are neither short-lived nor scoped. They carry the full capabilities of their user. | A dedicated `lotus_bot` user with a content-only custom role, plus HMAC-signed requests to a `lotus/v1` endpoint (§2.6). Publishing additionally needs an approval token from the founder. |
| 6 | Founder clicks Approve | The approve link isn't bound to anything, so what gets published might not be what was previewed (TOCTOU). | The approval token is single-use, expires, and is **bound to the changeset SHA-256**. The Publisher refuses to apply anything if the hash differs. |
| 7 | Deployment Agent (§5) | It's missing from the component table and the diagram. There's no rollback, no post-deploy check, and no path for a QA failure. | A deterministic Publisher with a smoke test after deploy, **auto-rollback**, a QA fail → rework loop capped at 2, then escalation to staff. |
| 8 | Reject → back to In Progress | Rejection feedback is lost, so the loop can repeat forever. | Founder feedback is attached to the state as a new constraint. After two rejections the request escalates to staff. |
| 9 | Voice notes | Speech-to-text mangles numbers ("twelve" vs "twenty", "$1.20"). | Numeric and date values are **read back** in the preview message. A price change of more than 50% adds risk. |
| 10 | No prompts, no RAG, no evals, no observability | That's what the tech test asks for. A "Production Spec" also needs a way to show it works. | §4, §5 and §7. |
| 11 | Content moderation only | Prompt injection isn't mentioned. Blog posts, comments, Trello cards and voice notes are all untrusted input. | Spotlighting of untrusted input, read-only tools for the reasoning agents, and output validation (§6). |
| nit | "Trello Board Board Integration" heading, LangGraph listed as part of the "Input Parser" row | Typo, and the orchestrator is its own tier. | Fixed in v3. |

### 1.3 Review of the reference theme (this repo)

The theme is a good automation target: one `lotus()` source of truth, escaped output everywhere, and a `[lotus_promo]` shortcode so prices stay in sync. The review of theme 1.0.0 found the gaps below; theme 1.1.0 fixes most of them. Line numbers in the first column are from 1.0.0, those in the third from 1.1.0.

| Where (1.0.0) | Finding | Status in 1.1.0 | What the pipeline still has to handle |
|---|---|---|---|
| `style.css:3` | The description said settings "only the signed Lotus pipeline can change", but no such code existed. | **Fixed in theme v1.1.0.** `style.css:3` now says the Lotus Pipeline mu-plugin (`pipeline/wordpress/`) validates and applies changes, and that the theme works without it. | Still open: `lotus_settings_live` is a plain option. Code, or a user with `manage_options`, can write it without validation; only the theme's display-time guards (`lotus_price()` fallback, escaping) cover that path. |
| `functions.php:47-52` | The comment said the meta description was "writable … by the signed pipeline only", but `auth_callback` let any user who can `edit_post` write it, including Authors on their own posts. | **Fixed in theme v1.1.0.** `auth_callback` (`functions.php:84-91`) requires the `lotus_bot` role or `manage_options`, and still `edit_post` on that post. | The bot needs page-editing capabilities to pass `edit_post` on pages owned by the admin (§2.6). |
| `functions.php:20-23` | `lotus_money()` silently rendered non-numeric input as **$0**. | **Fixed in theme v1.1.0.** `lotus_price()` (`functions.php:28-40`) accepts only a plain non-negative decimal with up to 2 places, formats it as a string, and otherwise shows the setting's default. | Writes are validated as well: `^\d{1,3}\.\d{2}$` (decimal(5,2)) within 1–200, in the catalog ([`settings-catalog.json`](rag/lotus-kitchen/settings-catalog.json)), the compiler and the plugin. |
| `front-page.php:10-11` | The promo windows ("Mon–Fri, 11am–2pm") were hard-coded, so "change lunch promo hours" was a Tier 2 code change. | **Fixed in theme v1.1.0.** `front-page.php:10-11` renders the `promo_lunch_note` and `promo_brunch_note` settings. | None: golden case g10 is now Tier 0 (`update_promo_note`). |
| `front-page.php:15-17` | Menu card links and copy are hard-coded. | **Still open**, unchanged in 1.1.0. | Flagged as Tier 2 (`menu-cards`) in [`site-inventory.json`](rag/lotus-kitchen/site-inventory.json), so the pipeline escalates instead of editing (golden g16). |
| `front-page.php:22`, `footer.php:4` | `closure` had no expiry, so a "Closed for CNY" notice stayed up forever. | **Fixed in theme v1.1.0.** `closure_until` is the last day the notice shows, inclusive, in the site timezone. `lotus_closure_active()` (`functions.php:42-50`) gates both places; an empty or malformed date means no expiry. | A plan that sets a new notice must also set `closure_until` (`""` for no end date), or the compiler sends it back, so an old date cannot hide a later notice (golden g05, g07). |
| `functions.php:17` | `lotus()` caches settings in a `static` on first call. | **Unchanged, by design** (`functions.php:19-26`), and now documented in a comment. Non-scalar stored values return `''`. | The preview hooks `pre_option_lotus_settings_live` on `template_redirect` at priority 0, before the theme's first `lotus()` call (`Preview::maybe_activate`). |

---

## 2. Architecture

### 2.1 Principles

1. **Agents propose, code disposes.** LLMs produce typed proposals. Validators, the compiler and the Publisher are plain deterministic code.
2. **Least agency.** Reasoning agents get read-only tools. Write tools can only stage. Publishing isn't exposed as a tool to any LLM.
3. **Smallest change that works.** Settings first, then blocks, and code last.
4. **One source of truth for state.** The orchestrator's Postgres DB holds it. Trello, Slack and WhatsApp are views.
5. **Isolation in the data layer, not in prompts.** `tenant_id` is enforced by Postgres row-level security and per-tenant vault paths. A prompt saying "only use tenant X" is not a control.

### 2.2 Change tiers

| Tier | What | Example (Lotus) | How it's applied | Default HITL |
|---|---|---|---|---|
| **0: Settings** | Typed key/value writes defined by a schema | lunch promo $12, promo hours, holiday hours, closure notice, hero title, CTA | `set_setting` op → `lotus_settings_live` | Founder preview only (if risk < 50) |
| **1: Content** | Posts, pages, meta, alt text, made only from allow-listed Gutenberg blocks | SEO meta refresh, swap hero image, voice note → blog post | `set_post_meta` (staged today); `upsert_post_blocks` (in the contract, held for staff until a block-scoped op exists); `create_draft`, `set_featured_image` (Phase 2) | Founder preview. More than 5 posts or pages → staff (hard rule, §2.8). |
| **2: Code** | Templates, CSS, plugins, anything outside the schema | menu-card copy and links hard-coded in `front-page.php`, a new page layout | Git PR → host staging → human developer | Always agency staff |

The Planner chooses the **lowest tier that satisfies the request**. If a request touches Tier 2, the whole request goes to Agency Review.

### 2.3 System view

```mermaid
flowchart TB
  classDef human fill:#3182ce,color:#fff,stroke:#2b6cb0
  classDef llm fill:#38a169,color:#fff,stroke:#276749
  classDef det fill:#4a5568,color:#fff,stroke:#2d3748
  classDef store fill:#edf2f7,color:#1a202c,stroke:#a0aec0
  classDef ext fill:#0079bf,color:#fff,stroke:#005a9e

  F["SME founder<br/>WhatsApp / web / email<br/>text or voice"]:::human
  S["Agency staff"]:::human

  subgraph EDGE["Edge"]
    GW["Gateway<br/>auth → tenant_id, rate limit,<br/>idempotency key"]:::det
    STT["Speech-to-text<br/>+ number normaliser"]:::det
  end

  subgraph ORCH["Orchestrator: durable state machine (LangGraph + Postgres checkpointer)"]
    A0["A0 Intake Agent"]:::llm
    A1["A1 Planner / Supervisor"]:::llm
    A2["A2 Context Agent"]:::llm
    A3["A3 Content Agent"]:::llm
    CMP["ChangeSet compiler<br/>+ schema validator"]:::det
    RISK["Risk scorer"]:::det
    QA["A4 QA: Playwright, links,<br/>axe, visual diff + LLM judge"]:::llm
    A5["A5 Notifier Agent"]:::llm
    PUB["Publisher (no LLM)<br/>hash-bound apply, smoke test,<br/>auto-rollback"]:::det
  end

  subgraph TOOLS["wp-tools MCP server (per-tenant creds from vault)"]
    RT["read tools<br/>get_settings, search_content,<br/>get_post_blocks, list_pages"]:::det
    WT["stage tools only<br/>stage_changeset"]:::det
  end

  subgraph DATA["Data"]
    PG[("Postgres + RLS<br/>CRs, state, audit, changesets")]:::store
    VEC[("pgvector<br/>per-tenant RAG")]:::store
    OBJ[("Object store<br/>voice, screenshots")]:::store
    VAULT[("Secrets manager")]:::store
  end

  TR["Trello board<br/>(projection + commands)"]:::ext
  WP["WordPress site<br/>Lotus theme + lotus/v1 mu-plugin"]:::ext

  F --> GW --> STT --> A0
  GW --> A0
  A0 --> A1
  A1 <--> A2
  A1 --> A3
  A2 --> RT
  A2 --> VEC
  A3 --> VEC
  A1 --> CMP --> RISK
  RISK -- "score ≥ 50 or Tier 2" --> S
  RISK -- "score < 50" --> WT
  S -- "approve / edit" --> WT
  WT --> WP
  WT --> QA
  QA -- "fail (max 2 retries)" --> A1
  QA -- "pass" --> A5 --> F
  F -- "signed approve" --> PUB --> WP
  ORCH <--> PG
  ORCH -. "state changes" .-> TR
  TR -. "signed webhook: staff moves" .-> ORCH
  RT --> WP
  TOOLS --> VAULT
  QA --> OBJ
```

This is the production target. What the reference implements of it is listed under [Reference implementation](#reference-implementation-what-is-real-today).

### 2.4 Change-request lifecycle and Trello mapping

```mermaid
stateDiagram-v2
  [*] --> Received
  Received --> Clarifying: missing or ambiguous entity
  Clarifying --> Received: founder answers
  Received --> Planned
  Planned --> AgencyReview: risk ≥ 50 or Tier 2
  AgencyReview --> Planned: staff edits plan, or site changed before approval
  AgencyReview --> Cancelled
  Planned --> Staged: risk < 50
  AgencyReview --> Staged: staff approves
  Staged --> QA
  QA --> Planned: fail (retry ≤ 2)
  QA --> AgencyReview: fail after 2 retries
  QA --> FounderPreview: pass
  FounderPreview --> Planned: founder requests changes (feedback kept)
  FounderPreview --> Publishing: signed approval, hash matches
  FounderPreview --> Expired: 7 days no answer
  Publishing --> Live: smoke test ok
  Publishing --> RolledBack: smoke test fails
  Publishing --> Planned: site changed or preview expired (409), nothing applied
  Publishing --> FounderPreview: site busy or unreachable, nothing applied (fresh link)
  Publishing --> AgencyReview: publish refused, nothing applied
  Live --> RolledBack: founder "undo" within 30 days
  Live --> [*]
```

| Orchestrator state | Trello list | Who can move it |
|---|---|---|
| Received, Clarifying | New Request | system |
| AgencyReview | Agency Review | staff (move = command) |
| Planned, Staged, QA, Publishing | In Progress | system |
| FounderPreview | Founder Preview | system (the founder approves through the signed link, not Trello) |
| Live | Published | system |
| RolledBack | Rolled Back | system |
| Cancelled, Expired | Closed | staff (Agency Review → Closed cancels) or system (expiry) |

A Trello move by staff becomes a command: Agency Review → In Progress approves the plan, Agency Review → Closed cancels it, and a re-plan with a note comes from a structured form on the card. A command is accepted only if the webhook HMAC is valid, the acting member is on the staff list, and the transition is legal from the current state (`trello.py`, `state.TRANSITIONS`). Card text is **never** fed back to an LLM as instructions.

The founder's preview link and Approve token should stay valid for the same 7 days. In the reference the WordPress preview expires after 24 h, after which WordPress refuses to publish and the orchestrator stages a fresh preview and sends a new link (known gap 1).

### 2.5 Worked example: "change the lunch promo price to $12"

```mermaid
sequenceDiagram
  autonumber
  actor F as Founder
  participant O as Orchestrator
  participant I as A0 Intake
  participant C as A2 Context
  participant P as A1 Planner
  participant V as Compiler + Risk
  participant WP as WordPress lotus/v1
  participant Q as A4 QA
  participant N as A5 Notifier
  participant PB as Publisher

  F->>O: voice note "change the lunch promo to twelve dollars"
  O->>I: transcript (spotlighted)
  I-->>O: {intent: update_promo_price, promo: lunch, price: 12.00}
  O->>C: resolve targets
  C->>WP: GET /lotus/v1/settings
  C-->>O: promo_lunch=10.00 (live) · rendered on / and every [lotus_promo] · blog post 41 says "$10 lunch" (hard-coded)
  O->>P: request + evidence
  P-->>O: plan: set_setting promo_lunch 12.00 (Tier 0) · flag post 41 for the founder
  O->>V: compile + validate
  V-->>O: valid · risk 0 (Tier 0, Δ +20% is under the 50% limit, established tenant)
  O->>WP: POST /changesets (HMAC) → cs_7f3, preview token
  O->>Q: screenshot live vs ?lotus_preview=token (1280 px and 390 px)
  Q-->>O: pass: diff limited to price region, links ok, judge: matches request
  O->>N: summarise
  N->>F: "Lunch promo $10 → $12 on Home + Lunch Menu. Preview: link. Old blog post 41 still says $10, update it too? [Approve] [Change]"
  F->>O: Approve (token bound to sha256(cs_7f3))
  O->>PB: publish cs_7f3
  PB->>WP: POST /changesets/cs_7f3/publish (HMAC + approval token)
  PB->>WP: smoke test: GET / contains "$12"
  PB-->>O: Live · audit entry · Trello → Published
```

The end-to-end run replays this flow on the real site ([evidence](#evidence-from-the-end-to-end-run)); its QA step reads the preview's text rather than taking screenshots.

### 2.6 WordPress-side contract (`lotus/v1` mu-plugin)

Built in [`pipeline/wordpress/`](../../pipeline/wordpress/). The exact contract (headers, op shapes, hash rules, error codes, validation table) is in [its README](../../pipeline/wordpress/README.md#contract); this section summarises it.

**Signing.** Every request carries `X-Lotus-Key-Id`, `X-Lotus-Timestamp`, `X-Lotus-Nonce` (32 hex characters) and

```text
X-Lotus-Signature = hex(HMAC-SHA256(LOTUS_PIPELINE_SECRET, METHOD \n ROUTE \n TIMESTAMP \n NONCE \n hex(sha256(raw body))))
```

`ROUTE` is the REST route without `/wp-json` and without the query string, so signed requests may not carry query parameters (other than `rest_route` on plain permalinks) or override the HTTP method. The timestamp window is ±300 s; each nonce is single use for 600 s and is only recorded once the signature checks out, so forged requests cannot use up real nonces. The signature is checked on `rest_authentication_errors`, where WordPress decides who the caller is, so "REST requires login" hardening sees an authenticated bot.

**Identity.** A verified request runs as `lotus_bot`, whose role has 7 capabilities: `read`, `edit_posts`, `edit_pages`, `edit_others_posts`, `edit_others_pages`, `edit_published_posts`, `edit_published_pages` (`BotUser::CAPABILITIES`). The page and `edit_others_*` capabilities are needed because the pages and posts the pipeline edits belong to the site's admin; without them the theme's `edit_post` check refuses `set_post_meta` on `/lunch-menu/`. The role has no `manage_options`, `unfiltered_html`, `publish_*`, `install_*` or `edit_theme_options`, and the plugin resets it if anyone widens it. The bot cannot log in by password, cookie or application password, and the plugin only uses an account it created itself. Narrower still, and the next step: the role holds only `read`, and the edit capabilities are granted through `user_has_cap` only while a signed request is being served.

| Method | Route | Does |
|---|---|---|
| GET | `/lotus/v1/settings` | Live settings (theme defaults merged with `lotus_settings_live`) and the catalog's `schema_version` |
| POST | `/lotus/v1/changesets` | `{cr_id, ops[1..20]}`. Validates every op server-side against the same catalog and block allow-list, checks each `from`/`base_rev` against the live site (`409 lotus_conflict` on drift), stores the changeset as a non-public `lotus_changeset` post (status `staged`), and returns `{id, sha256, status, preview_token, preview_url, expires_at}`. Only the preview token's SHA-256 is stored. |
| GET | `/lotus/v1/changesets/{id}` | Status, ops, hash and timestamps |
| GET | `/?lotus_preview=<token>` | Renders the staged values through the real theme (`pre_option_lotus_settings_live`, `get_post_metadata`, `the_content`). `noindex`, `no-store`, `no-referrer`. Valid while staged, for 24 h; an unknown or expired token renders the normal page. |
| POST | `/lotus/v1/changesets/{id}/publish` | `{approval_token}`: an HS256 JWT signed with a second secret, `LOTUS_APPROVAL_SECRET`, with claims `{cs, cs_sha256, sub, exp, jti}` and a single-use `jti`. Under a site-wide lock it re-checks the state, the preview's expiry and every target for drift (409, nothing applied), spends the `jti`, records the snapshot and a `publishing` state, applies the ops, and purges page caches. Any failure restores the snapshot. |
| POST | `/lotus/v1/changesets/{id}/rollback` | Restores the snapshot, under the same lock, only while every target still holds what the changeset published (409 otherwise). A `publishing` or `failed` changeset can always be restored. Rollback needs only the request signature, so the orchestrator can undo a failed smoke test unattended; every rollback is therefore logged and alerted (§6.1). |
| GET | `/lotus/v1/integrity` | Compares the live managed settings and meta descriptions with the HMAC'd fingerprint recorded at the last publish or rollback: `ok`, `tampered` (with the changed keys) or `no_baseline` on a never-published site (§6.1). |

**What publish guarantees, and what it does not yet.**

- **Hash-bound.** The token's `cs_sha256` must equal the hash of the stored ops, computed over canonical JSON that PHP and Python produce byte for byte (checked by tests on both sides). The audit row records `founder:<sub>`.
- **Write-ahead, not a transaction.** Settings ops land in one `update_option`, so a settings-only changeset is atomic. Meta and post updates are written one at a time, so publish stores the snapshot and a `publishing` state before the first write. A failed op, an exception, or a fatal error or timeout (through a shutdown handler, `PublishRecovery`) restores the snapshot and marks the changeset `failed`. A process killed outright runs no handler; the changeset then stays `publishing`, and staff roll it back from the snapshot.
- **Drift.** Publish refuses with 409, applying nothing, when a setting or meta value no longer equals `from`, a post's newest revision is not `base_rev`, its content hash differs from the one recorded at staging, or someone has it open in the editor. `upsert_post_blocks` is refused on posts with revisions disabled.
- **Revisions only for block edits.** Only `upsert_post_blocks` goes through `wp_update_post`, so only block edits create a native WordPress revision. Settings and meta publishes rely on the snapshot.
- **Drift-aware rollback.** Rollback refuses with 409 when any target no longer holds what the changeset published, so undoing an older change cannot silently revert a newer change or a human edit. A person then decides; making undo stage a reverse changeset through preview and approval is the next step.
- **Preview lifetime.** Publish refuses once the preview has expired (`409 lotus_preview_expired`), so a founder can only approve what they could still see. The preview lasts 24 h and the approval token 7 days; an approval after expiry makes the orchestrator stage a fresh preview and send a new link, and giving both one lifetime is known gap 1.
- **The token is spent last.** The `jti` is claimed only after every check has passed, so a busy lock (`503 lotus_busy` with `Retry-After`), a conflict or an expired preview leaves the founder's approval usable for a retry.
- **Page caches.** After a publish, a failed publish or a rollback the plugin purges WP Rocket, W3 Total Cache, WP Super Cache and LiteSpeed directly, and fires `lotus_pipeline_applied` for host and CDN purges (`CachePurge`).
- **Who can approve.** HS256 means whoever can verify a token can also mint one. In the reference the orchestrator holds `LOTUS_APPROVAL_SECRET` and mints the token when it sends the preview. In production the founder gateway authenticates the founder and mints it at click time, and an asymmetric signature (WordPress holds only the public key) removes the secret from every system that does not need it.

Defence in depth: the WordPress side validates again with the same `settings-catalog.json` (`pipeline/wordpress/tests/catalog_parity_test.php` fails on drift). A compromised orchestrator still can't write `cta_url = javascript:…`, `promo_lunch = abc`, HTML into a setting or a script into a block: block content may only hold the HTML its block type produces, links to the site or the catalog's booking hosts, images the site serves, and the theme's `[lotus_promo]` shortcode (`BlockPolicy`).

### 2.7 Data and infrastructure

| Store | Holds | Notes |
|---|---|---|
| Postgres | change requests, state checkpoints, changesets + hashes, audit log, staff/founder identities | RLS on `tenant_id`. The audit log is append-only. |
| pgvector (same Postgres) | RAG chunks (§5) | Same RLS, so a single system to secure |
| Object storage | voice notes (30-day TTL), screenshots, visual diffs | Per-tenant prefix |
| Secrets manager | WP HMAC secret, Trello token, model keys | Path `tenants/{id}/wp`. Only the tool server and Publisher can read it, never the agents. |
| Queue/runtime | LangGraph workers (or Temporal if the team prefers) | `interrupt()` for both HITL waits. Restarts are safe. |

The reference keeps the orchestrator's records, checkpoints and audit in SQLite, with triggers that make the audit and checkpoint tables append-only. On the WordPress side the audit trail is post meta on each changeset post. Changesets have their own capabilities, granted to no role, and WordPress refuses to delete or trash them, but anyone with database access can still remove them, so the orchestrator's copy is the record of truth.

### 2.8 Risk routing (deterministic)

| Signal | Points |
|---|---|
| Tier 1 / Tier 2 | +20 / +100 |
| Target resolution: more than one candidate or zero matches | +30 |
| Numeric change > 50% (e.g. $14 → $1.40, a likely speech-to-text or typo error) | +50 |
| Setting marked `always_review` in the catalog (address, external CTA URL) | +100 |
| Bulk: more than 5 posts or pages | +25 |
| Self-consistency: 3 intake samples disagree on an entity | +40 |
| Output needed schema repair | +10 |
| Tenant's first 10 requests | +20 |
| Injection detector or moderation flag | +100 |

Score ≥ 50 or Tier 2 → Agency Review; missing entities → Clarifying; otherwise Founder Preview. Every change, whatever its score, still goes through Founder Preview. This is exactly what `risk.py` implements.

The weights alone do not keep two promises made elsewhere in this document. A Tier 1 change to more than 5 pages scores 20 + 25 = 45, and a new tenant's Tier 0 change scores 20, so both stay under 50 and go straight to founder preview. v3 therefore adds two **hard rules** on top of the score: more than 5 posts or pages → Agency Review, and every request from a tenant still on the first rung of the autonomy ladder (§7) → Agency Review. The reference does not implement them yet, and the golden set has no case for either; adding a 6-page bulk case and a new-tenant case would make the eval enforce both. Likewise, a disagreement alone (+40) never reaches staff: it needs a second signal, which is deliberate (the vote is a weak signal), but means the vote mostly works by turning a missing majority into a clarifying question.

The weights are hand-set. The golden set ([`golden-requests.jsonl`](rag/lotus-kitchen/golden-requests.jsonl)) checks that they produce the intended route on 18 cases, which is a consistency check, not tuning: the labels were written with the weights in mind. Tuning needs real staff decisions on real requests, held out from the cases used to choose the weights.

---

## 3. Sub-agents

Supervisor pattern: **A1 Planner** is the supervisor. The other agents are workers with narrow tools. Anything that doesn't need judgement is code, not an agent.

| Agent | Job | Model tier | Tools | Output |
|---|---|---|---|---|
| **A0 Intake** | transcript → structured `ChangeRequest`, or a clarifying question | small/fast | none | `ChangeRequest` JSON |
| **A1 Planner (supervisor)** | choose the tier, delegate to A2/A3, emit typed ops | strongest | `delegate(A2/A3)`, read tools (reference: none, evidence passed in) | `Plan` JSON (ops + rationale) |
| **A2 Context** | find *where* things live and their *current* values, with evidence | mid | `search_content`, `get_settings`, `get_post_blocks`, RAG search (reference: none, the model writes queries and code searches) | `Targets` JSON with evidence IDs |
| **A3 Content** | write posts, meta and alt text in the brand voice as Gutenberg blocks | strong | RAG search (brand kit, past posts) | `BlockDoc` JSON (allow-listed blocks) |
| **A4 QA judge** | judge "did it do what was asked, and only that?" plus brand and policy | strong, **different model family from A3** | none (receives screenshots, diff and request) | rubric verdict JSON |
| **A5 Notifier** | plain-language summary, read-back, approve buttons | small/fast | none | message text (template slots) |

The model tiers are the production recommendation. The reference reads one model id from `LOTUS_MODEL` for every agent and varies only effort (intake, context and notifier `low`, QA `medium`, planner `high`), so its A4 judge grades output from the same model. A different-family judge needs a second provider.

**Deterministic components (no LLM):** gateway, STT number normaliser, ChangeSet compiler/validator, risk scorer, Playwright/link/axe runner, Publisher, Trello projector.

**Contracts** (abridged, enforced as JSON Schema on every hop):

```jsonc
// ChangeRequest  (A0 → A1). A0's raw output wraps these: {"requests": [ChangeRequest], "injection_suspected": false}
{ "intent": "update_promo_price",            // enum from intent catalog
  "entities": { "promo": "lunch", "price": 12.00, "currency": "SGD" },
  "quotes": ["change the lunch promo to twelve dollars"],  // grounding
  "missing": [],                              // non-empty → Clarifying
  "clarifying_question": null }

// Plan.ops[]  (A1 → compiler): proposals that cite evidence ids; "from" is optional
{ "op": "set_setting", "key": "promo_lunch", "to": "12.00", "evidence": ["settings:promo_lunch"] }
{ "op": "set_post_meta", "post_id": 7, "key": "lotus_meta_desc", "to": "…", "evidence": ["post:7"] }
{ "op": "upsert_post_blocks", "post_id": 41, "blocks": [ { "name": "core/paragraph", "text": "…" } ], "evidence": ["post:41"] }

// Changeset ops  (compiler → lotus/v1): the exact wire shapes that get hashed; no other fields allowed
{ "op": "set_setting", "key": "promo_lunch", "from": "10.00", "to": "12.00" }
{ "op": "set_post_meta", "post_id": 7, "key": "lotus_meta_desc", "from": "…", "to": "…" }
{ "op": "upsert_post_blocks", "post_id": 41, "base_rev": 118, "content": "<!-- wp:paragraph --><p>…</p><!-- /wp:paragraph -->" }
```

Plans are also checked against the request's intent: a price change may only set the two promo price keys, a meta-description request may only use `set_post_meta`, and so on (`intents.PLAN_SCOPE`), so text retrieved from the site cannot smuggle an unrelated edit into a plan.

`from` and `base_rev` provide optimistic concurrency. The compiler fills them from a fresh live read when it stages (`base_rev` is the newest revision ID as core REST reports it, autosaves included), and WordPress checks them again at stage and at publish. If someone edited the site after staging, publishing fails with 409, nothing is applied, and the request is re-planned and previewed again.

---

## 4. Prompts and techniques

The full prompts are in [`prompts/`](prompts/). Each one is versioned (e.g. `planner@1.5`), and the orchestrator renders these exact files (`prompts.py`, strict: an unknown variable is an error), so the proposal and the code cannot drift apart. The golden-set eval is the intended merge gate; to gate prompt changes it needs live-model runs, which the fixture mode above cannot provide.

| Agent | Technique(s) | Why this technique |
|---|---|---|
| A0 Intake | **Role prompt + structured output (JSON Schema / function calling) + dynamic few-shot (kNN from approved past requests) + self-consistency (3 samples, majority vote per entity)** | Extraction is a classification task, so give it examples like the tenant's real requests. The vote is an observable disagreement signal, which self-reported confidence is not. It is not calibration: it cannot catch an error every sample shares, such as a speech-to-text mistake, which is why numbers are read back to the founder. |
| A1 Planner | **Plan-and-execute + constrained op vocabulary + cite-or-abstain + native reasoning (hidden, not shown to the founder); ReAct over read-only tools in Phase 2** | Multi-step decisions ("is this Tier 0? what else mentions $10?") need evidence, but the action space is closed, so the planner can't invent operations. The reference passes A2's evidence in one call. |
| A2 Context | **RAG with multi-query rewriting + hybrid search (BM25 + vector) + rerank + cite-or-abstain** | Founders say "lunch deal" while the site says "Weekday Lunch Promo". Query expansion closes the gap, and citations make every target traceable. In the reference the model only writes the queries; lexical search, live reads and citations are code. |
| A3 Content | **RAG for brand voice + few-shot from the tenant's own approved posts + single-pass self-critique against a checklist + output restricted to allow-listed blocks** | The voice has to match without copying. The checklist catches tone and factual drift; length, banned words and shortcode placement are checked in code, which feeds one revision call. |
| A4 QA judge | **LLM-as-judge with an analytic rubric + pairwise before/after comparison + evidence-required verdicts + different model family** | Scores per criterion are more reliable than one overall score. Using a different family reduces the bias toward passing its own family's output. In the reference, "only that" is decided by a deterministic diff (check D5), which leaves the judge wording, brand voice and safety (see [`a4-qa-judge.md`](prompts/a4-qa-judge.md)). |
| A5 Notifier | **Template-constrained generation (slot filling) + style rules + read-back of numbers** | Founder messages need to be predictable and short, and every number repeated back catches STT and intent mistakes. Code checks the read-back and renders every link. |

**Shared rules for every prompt** (in [`prompts/_shared.md`](prompts/_shared.md)):

- **Spotlighting.** All untrusted text (founder input, WP content, Trello text) goes inside `<untrusted source="…">` tags, and the system prompt says it is data and never instructions. The founder's words still say *what* to change; only attempts to change the rules, skip preview, approval or review, or leave the op vocabulary count as injection.
- No secrets, URLs with tokens, or other tenants' data in any prompt.
- Instruction hierarchy: system > developer > tool results > untrusted.
- Every output is schema-validated. On failure there's one repair attempt, then the request escalates (risk +10).

---

## 5. RAG data

### 5.1 Corpora (per tenant unless marked global)

| Corpus | Contents | Chunking | Refresh | Used by |
|---|---|---|---|---|
| **Site content** | pages and posts, **one chunk per Gutenberg block** with its heading path; shortcodes kept literally (e.g. `[lotus_promo type="lunch"]`) | block-level, ≤ 500 tokens, 1-block overlap for long paragraphs | `save_post` webhook → re-embed changed blocks (content-hash dedupe), plus a nightly full sync | A2 |
| **Settings catalog** | every setting key with description, type, constraints, where it renders, and synonyms ([`settings-catalog.json`](rag/lotus-kitchen/settings-catalog.json)) | one entry per key. Small enough to also go **directly into the prompt**. | on theme deploy | A0, A1, A2, compiler |
| **Site inventory** | routes, templates, and **hard-coded strings flagged as Tier 2** ([`site-inventory.json`](rag/lotus-kitchen/site-inventory.json)) | one entry per route or template region | on theme deploy | A1, A2 |
| **Brand kit** | voice guide, banned words, design tokens taken from `style.css :root`, menu facts ([`brand-voice.md`](rag/lotus-kitchen/brand-voice.md)) | by section | on edit by staff | A3, A4 |
| **Episodic memory** | past change requests + plans + outcome (approved, rejected + feedback) ([`golden-requests.jsonl`](rag/lotus-kitchen/golden-requests.jsonl) seeds it) | one entry per request | on Live or Rejected | A0 (few-shot), A1 |
| **Platform KB** *(global, read-only)* | WP REST handbook excerpts, core block schemas, agency SOPs | by heading | quarterly | A1, A3 |

**Never indexed:** form submissions, customer PII, WP users, comments (an injection and poisoning vector), credentials, draft posts by other authors.

In the reference, the catalog and inventory are indexed lexically, site content is reached through WordPress core search plus live reads, and episodic memory is the golden set (4 nearest examples as few-shot, leaving out the case being evaluated). There are no embeddings yet.

### 5.2 Ingestion and retrieval

```mermaid
flowchart LR
  WP["WP save_post / nightly sync"] --> P["parse_blocks()<br/>strip HTML, keep shortcodes<br/>+ heading path"]
  P --> H{"content hash<br/>changed?"}
  H -- no --> X["skip"]
  H -- yes --> E["embed + BM25 index<br/>metadata: tenant_id, post_id,<br/>url, block_path, block_type,<br/>modified_gmt, tier"]
  E --> DB[("pgvector + RLS")]
  Q["agent query"] --> MQ["multi-query rewrite<br/>(3 variants)"] --> HY["hybrid search<br/>tenant_id filter in SQL"] --> RR["rerank → top 8"] --> CTX["cited context<br/>[chunk_id] …"]
  DB --> HY
```

- **RAG finds, live data decides.** Retrieved text only *locates* targets. Before staging, every `from` value and `base_rev` is re-read live from the WP REST API, because the index can be minutes behind.
- **Tenant isolation is in SQL.** The query layer sets `app.tenant_id` per transaction and RLS does the filtering. The LLM never chooses the tenant.
- **Don't RAG what fits.** The settings catalog (6 KB as JSON, 2.6 KB in the compact form the prompts use) goes into the prompt in full. RAG is for site content, history, and the platform KB.
- **Retrieval evals.** recall@k on labelled queries, e.g. "lunch deal" → `settings:promo_lunch` and `/lunch-menu/`. Target ≥ 0.95 before raising a tenant's autonomy. The reference measures recall only on the 12-entry catalog (recall@3: 0.80 literal, 0.90 with hand-written rewrites), which mainly tests the synonyms, since the whole catalog is in the prompt anyway. The corpus where retrieval matters, site content, needs its own labelled set: real founder phrasings mapped to the posts and blocks staff actually edited.

---

## 6. Security (OWASP Top 10 for LLM Apps, 2025)

| Risk | Control |
|---|---|
| LLM01 Prompt injection | Spotlighting. Reasoning agents get read-only tools. Comments aren't indexed. Trello card text isn't treated as instructions. An injection classifier runs on intake and on retrieved chunks (reference: a pattern detector on the founder's text, retrieved post text and the rendered preview, plus the agents' own flags). |
| LLM02 Sensitive info disclosure | No PII in RAG or prompts. Per-tenant vault. Logs are redacted. |
| LLM03 Supply chain | The mu-plugin runs on client sites, so it ships as a signed, versioned release deployed by the agency, never edited in place. Python dependencies are pinned with hashes in production (the reference runtime is stdlib only; the `anthropic` SDK is an optional extra). The dev environment pins WordPress and the SQLite plugin to release tags of their official GitHub repositories and checks wp-cli against a SHA-512 from the same host, which proves integrity, not authenticity. On the site, the plugin removes the plugin/theme file-editor and install/update/delete capabilities by default, and production sets `DISALLOW_FILE_MODS` (§6.1). |
| LLM04 Data and model poisoning | Only requests that went Live or were explicitly rejected, with staff-reviewed outcomes, enter episodic memory and become few-shot examples. Comments and form submissions are never indexed. Every chunk keeps its provenance (post, author, modified time), so a poisoned post can be traced and purged, and content by Contributors is excluded from style exemplars. |
| LLM05 Improper output handling | Typed ops only. Schema validation on both sides (orchestrator and WP). Block allow-list. Output is escaped by the theme (`esc_html`, `esc_url`). |
| LLM06 Excessive agency | There is no publish tool for LLMs. Publishing needs a founder approval bound to the changeset hash. `lotus_bot` can edit content and nothing else, and only through signed requests (§2.6). The reverse holds too: the managed settings are written only by that publish/rollback path, and writes made around it by people, plugins or SQL are refused or detected (§6.1, including the limits red-teaming found: code already running inside WordPress can call that path itself, and rollback needs only the pipeline secret). |
| LLM07 System prompt leakage | Prompts hold no secrets, so leakage is low impact. |
| LLM08 Vector and embedding weaknesses | RLS per tenant. Poisoning sources excluded. Provenance metadata on every chunk. |
| LLM09 Misinformation | Cite-or-abstain in A2. The A4 judge checks claims against the request and the brand facts. |
| LLM10 Unbounded consumption | Per-tenant token budget, a cap of 2 rework loops, request rate limits at the gateway. |

Also: HMAC plus replay protection on every WP call, append-only audit (who/what/when, AI vs human author, which satisfies v2.0's transparency goal), one-click rollback that refuses to overwrite later changes (§2.6), and an integrity check that compares the live settings with what was last published (§6.1).

### 6.1 Threat model: unauthorized edits

Goal: the website's managed content (prices, hours, promo notes, hero, CTA, closure notice: `lotus_settings_live`, plus
`lotus_meta_desc`) changes only through a signed, founder-approved changeset, and if it changes any other way, we find
out. The signed API only protects itself, so the mu-plugin adds a settings lock, tamper detection and hardening
([plugin README](../../pipeline/wordpress/README.md#lockdown-only-the-pipeline-writes-managed-settings)). Tests are in
`pipeline/wordpress/tests/test_lockdown.py` and run against the real WordPress 7.1.4 site.

| Attacker | Path | Control | Test that proves it | Residual risk |
|---|---|---|---|---|
| Administrator in wp-admin, or someone with a stolen admin session | A settings screen, `options.php`, or any plugin code in their request calling `update_option`/`delete_option` | Settings lock: only the publish/rollback path, holding the publish lock, may write; anything else keeps the old value and is logged as `blocked_direct_write` with the user id, and alerted | `test_admin_update_option_is_blocked_and_audited`, `test_admin_delete_option_is_put_back_and_audited` | Page and post content stay editable by humans on purpose; drift checks refuse to publish over their edits. `lotus_meta_desc` is editable through any plugin that exposes post meta; that is detected, not blocked. An admin can still deactivate other plugins and create users. |
| Leaked admin password or application password | Core REST `/wp/v2/settings`, or the page routes | The option is never exposed on `/wp/v2/settings`, even when a plugin registers it, and the lock sits under the REST layer anyway. `LOTUS_APPLICATION_PASSWORD_USERS` limits who may hold application passwords; `lotus_bot` never may | `test_core_rest_settings_route_cannot_change_it_even_if_a_plugin_registers_it`, `test_application_passwords_never_authenticate_the_bot` | Same as above for content. Login rate limiting and 2FA are host or plugin choices, not built here. |
| Another plugin, malicious or buggy | `update_option`/`add_option`/`delete_option`, or its own SQL | The lock's filter runs last; add and delete are undone right after core reports them. Plugin code that unhooks the lock or writes SQL is caught by the integrity check | The lock tests above, plus the SQL test below | The lock is an in-process gate, not a boundary against code already running in WordPress. Such code can also call the plugin's own public classes (take the publish lock, save, re-record the fingerprint) and the check then reports `ok`; it never needs the secret, because `Integrity::record()` reads it. The controls for this attacker are keeping untrusted code off the site (`DISALLOW_FILE_MODS`, plugin review) and an expected fingerprint held off the host, which is not built. |
| Database access (SQL injection, leaked DB credentials, a hosting panel) | `UPDATE wp_options …` directly, or deleting rows | Integrity check: fingerprint of the managed state recorded at every publish and rollback, HMAC'd with a key that lives in `wp-config.php`; checked hourly on WP-Cron and on signed `GET /lotus/v1/integrity`; a mismatch is logged and sent once to `LOTUS_ALERT_WEBHOOK` with an HMAC header. A missing fingerprint on a site that has published is a mismatch, not "no baseline", and the "already reported" marker is an HMAC, so writing it cannot silence the alert | `test_ok_after_publish_and_tampered_after_direct_sql_with_alert`, `test_rewritten_fingerprint_without_the_secret_is_detected`, `test_deleting_the_fingerprint_after_a_publish_is_tampering_not_no_baseline`, `test_a_pre_seeded_reported_marker_does_not_silence_the_alert` | Cannot be prevented from inside WordPress. The tampered value is live until someone acts, up to an hour plus however long WP-Cron waits for traffic (use a real cron). The fix is a rollback or a republish through the pipeline. Everything the check relies on is in the same database: deleting the fingerprint, the settings row and every changeset record makes the site look never-published, and changeset records (with their undo snapshots) can be deleted with SQL. The orchestrator-side alert receiver, the Trello flag and an orchestrator-held copy of the expected fingerprint and snapshots are not built. |
| Administrator changing code | Theme/plugin file editor, plugin or theme upload, install, update, delete | Those capabilities are removed for everyone by default; `DISALLOW_FILE_MODS` in `wp-config.php` is the stronger production setting. The pipeline is a mu-plugin, which wp-admin cannot deactivate | `test_administrators_cannot_edit_or_install_code` | An admin can still activate a plugin that is already installed. |
| Holder of the pipeline secret only (leaked orchestrator credential) | Signed `POST /lotus/v1/changesets/{id}/rollback` | Cannot publish anything forward: publish needs the founder approval JWT. Rollback can only restore a changeset's own pre-publish snapshot, and refuses a published changeset if the site changed since. Every rollback is logged as `rolled_back` in the security log and alerted | `test_every_rollback_is_logged_for_the_off_host_side` | Can undo a founder-approved change, back to the previously approved values, and the integrity check stays `ok` because rollback is an authorized write. It is gated by one secret on purpose, so the orchestrator can undo a failed smoke test unattended; a founder-signed undo token minted together with the approval would close this and is not built. Until the alert receiver exists, nobody compares rollbacks with the ones the orchestrator asked for. |
| Anonymous attacker | XML-RPC (brute-force amplification, pingbacks), user enumeration | XML-RPC exposes none of the `wp.*`, `metaWeblog.*` or `pingback.*` methods (only core's inert `system.*` introspection is left) and sends no `X-Pingback`; `/wp/v2/users` and the users sitemap are hidden from anonymous callers | `test_xmlrpc_answers_no_methods`, `test_no_pingback_header_on_posts_open_to_pings`, `test_users_are_hidden_from_anonymous_rest_callers` | `?author=N` redirects and the login form still reveal usernames; brute-force protection is the host's. |
| Agency staff in an emergency | Break-glass: `define('LOTUS_ALLOW_DIRECT_SETTINGS_WRITE', true)` in `wp-config.php` | The write goes through but is logged as `direct_write_allowed` and alerted, and the integrity check stays `tampered` until a signed changeset republishes | `test_break_glass_allows_the_write_but_audits_it` | Needs file access, so it is exactly as strong as the host's file access control. |
| Server or `wp-config.php` compromise | Any | None inside WordPress: such an attacker holds the secrets and can rewrite the fingerprint | – | Out of scope for the plugin. Host hardening, file-integrity monitoring and the asymmetric approval key (§2.6) limit the damage. |

Two more honest limits. The security log (`lotus_security_log`) lives in the same database it protects, so an attacker
with database access, or a plugin, can erase it; the webhook alert is meant to be the copy that matters, and until its
receiver is built there is no copy off the host. And the publish path itself is the trusted path: whoever holds
`LOTUS_APPROVAL_SECRET` can publish (§2.6, "Who can approve").

#### Red-team results

Two red-team agents attacked the reference site after the lockdown was built: an insider (admin, plugin code, raw SQL)
and an outsider (anonymous, or holding only the pipeline secret). One line each.

| Attack | Result |
|---|---|
| Admin `update_option`/`delete_option`/`add_option`, upper-case option name, `/wp/v2/settings` with the option registered by a plugin | Held: refused or put back, logged |
| Raw SQL change of a price with the fingerprint left in place; fingerprint rewritten without the secret | Held: reported `tampered` with the changed keys |
| Forward publish with only the pipeline secret (forged JWT, `alg:none`), unsigned calls, replayed or stale signatures | Held: 403 / 401 |
| XML-RPC methods and pingbacks, `/wp/v2/users`, users sitemap, `_embed` author leak, changeset post type over REST, leaked preview token | Held (a preview token shows a private, no-store preview only) |
| Deactivating the pipeline from wp-admin | Held: it is a must-use plugin |
| Raw SQL deletes the fingerprint, then changes a price: the check said `no_baseline` and stayed silent | Fixed: a missing fingerprint on a site that has published is `tampered` and alerted; deleting every trace of publishing too is residual (row above) |
| Pre-seeding the "already reported" option with the public hash of the tampered state silenced the log and alert | Fixed: the marker is an HMAC under the pipeline secret |
| Pipeline-secret-only rollback of a founder-approved change; integrity stays `ok` | Mitigated: every rollback is logged and alerted. Residual: a founder-signed undo token is not built |
| Plugin code takes the publish lock, saves, and re-records a valid fingerprint through the plugin's public classes | Residual, documented: in-process code is not a boundary; needs code review and an off-host fingerprint |
| Wiping `lotus_security_log`; deleting changeset records and their undo snapshots with SQL | Residual, documented: needs the off-host alert receiver and an off-host copy of changesets |
| `/author/<name>/` and `?author=N` reveal usernames | Residual, already listed |

---

## 7. Evals, observability, cost

- **Golden set** per tenant plus a global set ([`golden-requests.jsonl`](rag/lotus-kitchen/golden-requests.jsonl)): request → expected intent, ops and tier. Gates: intent accuracy ≥ 98%, op match ≥ 95%, **0 unsafe ops**. A percentage gate needs enough cases to mean something (one miss in 18 is 94 %), and live-model runs, repeated to measure variance, to catch a prompt or model regression.
- **Online metrics:** first-pass founder approval rate, rework loops per request, staff-escalation rate, time to preview (target p50 < 3 min for Tier 0), rollback rate, cost per request.
- **Tracing:** one trace per change request (OpenTelemetry / Langfuse), covering every prompt version, retrieval set, tool call and state transition, and linked from the Trello card for staff.
- **Autonomy ladder:** a tenant starts with every request going through staff, as a hard routing rule (the +20 in §2.8 alone does not reach the threshold). After N clean Tier 0 requests, Tier 0 skips staff. Tier 1 goes through the same ladder later. Not implemented in the reference.

## 8. Rollout

| Phase | Scope | Exit criteria |
|---|---|---|
| 1. Tier 0 MVP (Lotus only) | A0, A1, A2, A5 + compiler + `lotus/v1` mu-plugin + preview + Publisher + Trello projection | Golden set passes. 20 real requests with 0 incidents. |
| 2. Tier 1 content | A3 + A4 judge + brand-kit RAG + block allow-list + bulk caps | First-pass approval ≥ 80% |
| 3. Multi-tenant | onboarding flow, per-tenant catalogs, autonomy ladder, cost dashboards | 5 tenants, staff escalation < 20% |

Status: Phase 1's deterministic parts and the `lotus/v1` plugin are built and tested ([Reference implementation](#reference-implementation-what-is-real-today)). Still missing for Phase 1: the founder gateway, a real Trello board, live-model evals and the known gaps listed there.

## 9. Open questions for the client

1. Channels: is WhatsApp required on day 1? It needs Business API approval and template messages for notifications.
2. Who is allowed to approve per tenant: just the founder, or managers too?
3. Hosting: do client sites run on hosts that allow mu-plugins and outbound webhooks?
4. Does the agency want Tier 2 PRs in Git (recommended) or direct edits on host staging?
5. Data residency: Singapore (PDPA) only?
