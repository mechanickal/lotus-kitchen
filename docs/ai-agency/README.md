# Lotus Pipeline: Proposed Architecture for AI WordPress Automation

**v3 proposal**: a review and rework of *"AI Agency Architecture & WordPress Automation, Production Specification v2.0"*, using this repo's **Lotus Kitchen** theme as the reference site.

| Brief item | Where |
|---|---|
| 1. Architecture | [§2 Architecture](#2-architecture) |
| 2. Sub-agents | [§3 Sub-agents](#3-sub-agents) |
| 3. Prompts (+ technique) | [§4 Prompts and techniques](#4-prompts-and-techniques), full prompts in [`prompts/`](prompts/) |
| RAG data | [§5 RAG data](#5-rag-data), seed data in [`rag/lotus-kitchen/`](rag/lotus-kitchen/) |
| Slide-ready diagrams | [`diagrams/`](diagrams/) (PNG renders of every Mermaid chart below) |

## TL;DR

1. **Keep** v2.0's good parts: WordPress-only scope, Trello as the agency's single pane of glass, and the two human checkpoints (agency + founder).
2. **Trello stops being the queue.** A durable state machine (LangGraph with a Postgres checkpointer) owns the workflow. Trello becomes a *projection* that humans read, plus a signed command channel.
3. **The LLM never writes to production.** Agents can only *stage* typed operations. A deterministic Publisher with no LLM applies the exact changeset the founder approved, which is bound by hash.
4. **Most requests should not be "code generation".** "Change the lunch promo to $12" is a single typed settings write (`promo_lunch = 12.00`), not N page edits. The Lotus theme already supports this through `lotus()` and `[lotus_promo]`. Changes are sorted into tiers (settings → content → code), and only code goes to humans.
5. **Previews don't need a staging clone.** Staged changes render on the live site behind a signed preview token, the same idea as WordPress core's Customizer changesets. That's cheaper, fully accurate, and there's no drift.
6. **v2.0 has no prompts and no RAG.** v3 defines six sub-agents, each with a named prompting technique, plus five per-tenant RAG corpora with hard tenant isolation.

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
| 5 | Application passwords "accessed via short-lived scoped tokens" | WP application passwords are neither short-lived nor scoped. They carry the full capabilities of their user. | A dedicated `lotus_bot` user with a minimal custom role, plus HMAC-signed requests to a `lotus/v1` endpoint (§2.6). Publishing additionally needs an approval token from the founder. |
| 6 | Founder clicks Approve | The approve link isn't bound to anything, so what gets published might not be what was previewed (TOCTOU). | The approval token is single-use, expires, and is **bound to the changeset SHA-256**. The Publisher refuses to apply anything if the hash differs. |
| 7 | Deployment Agent (§5) | It's missing from the component table and the diagram. There's no rollback, no post-deploy check, and no path for a QA failure. | A deterministic Publisher with a smoke test after deploy, **auto-rollback**, a QA fail → rework loop capped at 2, then escalation to staff. |
| 8 | Reject → back to In Progress | Rejection feedback is lost, so the loop can repeat forever. | Founder feedback is attached to the state as a new constraint. After two rejections the request escalates to staff. |
| 9 | Voice notes | Speech-to-text mangles numbers ("twelve" vs "twenty", "$1.20"). | Numeric and date values are **read back** in the preview message. A price change of more than 50% adds risk. |
| 10 | No prompts, no RAG, no evals, no observability | That's what the tech test asks for. A "Production Spec" also needs a way to show it works. | §4, §5 and §7. |
| 11 | Content moderation only | Prompt injection isn't mentioned. Blog posts, comments, Trello cards and voice notes are all untrusted input. | Spotlighting of untrusted input, read-only tools for the reasoning agents, and output validation (§6). |
| nit | "Trello Board Board Integration" heading, LangGraph listed as part of the "Input Parser" row | Typo, and the orchestrator is its own tier. | Fixed in v3. |

### 1.3 Review of the reference theme (this repo)

The theme is a good automation target: one `lotus()` source of truth, escaped output everywhere, and a `[lotus_promo]` shortcode so prices stay in sync. Gaps the pipeline has to account for:

| Where | Finding | Impact on the pipeline |
|---|---|---|
| `style.css:3` | The description says settings "only the signed Lotus pipeline can change", but no such code exists. `lotus_settings_live` is a plain option, and anything with `manage_options` can write it unvalidated. | The `lotus/v1` endpoint and validation in §2.6 need to be built (a small mu-plugin). |
| `functions.php:47-52` | The comment says the meta description is "writable … by the signed pipeline only", but `auth_callback` lets any user who can `edit_post` write it, including Authors on their own posts. | Either fix the comment or check the bot role or signature in `auth_callback`. |
| `functions.php:20-23` | `lotus_money()` silently renders non-numeric input as **$0**. | Validate at write time: `decimal(6,2)` within the 1–200 range is enforced by the settings schema ([`settings-catalog.json`](rag/lotus-kitchen/settings-catalog.json)). |
| `front-page.php:10-11` | The promo windows ("Mon–Fri, 11am–2pm") are hard-coded in the template. | "Change lunch promo hours" is a **Tier 2 code change** today. Move these strings into settings (`promo_lunch_note`) to make it Tier 0. |
| `front-page.php:15-17` | Menu card links and copy are hard-coded. | Same as above. They're flagged in [`site-inventory.json`](rag/lotus-kitchen/site-inventory.json) so the Context Agent knows it can't edit them. |
| `front-page.php:22`, `footer.php:4` | `closure` has no expiry, so a "Closed for CNY" notice stays up forever. | Add `closure_until` (a date), and the theme hides the notice after it. |
| `functions.php:17` | `lotus()` caches settings in a `static` on first call. | A preview override has to hook `pre_option_lotus_settings_live` before the first `lotus()` call. That works because the hook runs before `wp_head`. |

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
| **0: Settings** | Typed key/value writes defined by a schema | lunch promo $12, holiday hours, closure notice, hero title, CTA | `set_setting` op → `lotus_settings_live` | Founder preview only (if risk < 50) |
| **1: Content** | Posts, pages, meta, alt text, made only from allow-listed Gutenberg blocks | voice note → blog post, SEO meta refresh, swap hero image | `upsert_post_blocks`, `set_post_meta`, `create_draft` | Founder preview. Bulk changes (>5 posts) also go through staff. |
| **2: Code** | Templates, CSS, plugins, anything outside the schema | promo hours inside `front-page.php`, new page layout | Git PR → host staging → human developer | Always agency staff |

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

### 2.4 Change-request lifecycle and Trello mapping

```mermaid
stateDiagram-v2
  [*] --> Received
  Received --> Clarifying: missing or ambiguous entity
  Clarifying --> Received: founder answers
  Received --> Planned
  Planned --> AgencyReview: risk ≥ 50 or Tier 2
  AgencyReview --> Planned: staff edits plan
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
  Live --> RolledBack: founder "undo" within 30 days
  Live --> [*]
```

| Orchestrator state | Trello list | Who can move it |
|---|---|---|
| Received, Clarifying | New Request | system |
| AgencyReview | Agency Review | staff (move = command) |
| Planned, Staged, QA | In Progress | system |
| FounderPreview | Founder Preview | system (the founder approves through the signed link, not Trello) |
| Live, RolledBack | Published / Rolled Back | system |

A Trello move by staff becomes `POST /commands {cr_id, action}`. It's accepted only if the webhook HMAC is valid, the acting member is on the staff list, and the transition is legal from the current state. Card text is **never** fed back to an LLM as instructions. Staff edits go through a structured form on the card (Trello Power-Up or custom fields).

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
  C-->>O: promo_lunch=10.00 (live) · rendered on / and every [lotus_promo] · blog post #41 says "$10 lunch" (hard-coded)
  O->>P: request + evidence
  P-->>O: plan: set_setting promo_lunch 12.00 (Tier 0) · flag post #41 for the founder
  O->>V: compile + validate
  V-->>O: valid · risk 10 (Δ +20%)
  O->>WP: POST /changesets (HMAC) → cs_7f3, preview token
  O->>Q: screenshot live vs ?lotus_preview=token (1280 px and 390 px)
  Q-->>O: pass: diff limited to price region, links ok, judge: matches request
  O->>N: summarise
  N->>F: "Lunch promo $10 → $12 on Home + Lunch Menu. Preview: link. Old blog post #41 still says $10, update it too? [Approve] [Change]"
  F->>O: Approve (token bound to sha256(cs_7f3))
  O->>PB: publish cs_7f3
  PB->>WP: POST /changesets/cs_7f3/publish (HMAC + approval token)
  PB->>WP: smoke test: GET / contains "$12"
  PB-->>O: Live · audit entry · Trello → Published
```

### 2.6 WordPress-side contract (`lotus/v1` mu-plugin)

Every request is signed: `X-Lotus-Signature: HMAC-SHA256(secret, method|path|timestamp|sha256(body))` with a ±300 s timestamp window and a nonce kept for replay protection. The request runs as `lotus_bot`, a custom role with `read`, `edit_posts` and `edit_published_posts`. It has no `manage_options`, `install_plugins`, `edit_theme_options` or `unfiltered_html`.

| Method | Route | Does |
|---|---|---|
| GET | `/lotus/v1/settings` | Live settings + schema version |
| POST | `/lotus/v1/changesets` | Validate the ops against the schema server-side too, store the result as `lotus_changeset` (a CPT, status `staged`), and return `{id, sha256, preview_token}` |
| GET | `/?lotus_preview=<token>` | `pre_option_lotus_settings_live` and `the_content` filters render the staged values. Responses are `noindex` and `no-store`, and the token expires after 24 h. |
| POST | `/lotus/v1/changesets/{id}/publish` | Requires a valid approval JWT where `cs_sha256` matches. Applies the change atomically, snapshots the previous values, and writes native post revisions. |
| POST | `/lotus/v1/changesets/{id}/rollback` | Restores the snapshot |

Defence in depth: the WordPress side validates again with the same `settings-catalog.json`. A compromised orchestrator still can't write `cta_url = javascript:…` or `promo_lunch = abc`.

### 2.7 Data and infrastructure

| Store | Holds | Notes |
|---|---|---|
| Postgres | change requests, state checkpoints, changesets + hashes, audit log, staff/founder identities | RLS on `tenant_id`. The audit log is append-only. |
| pgvector (same Postgres) | RAG chunks (§5) | Same RLS, so a single system to secure |
| Object storage | voice notes (30-day TTL), screenshots, visual diffs | Per-tenant prefix |
| Secrets manager | WP HMAC secret, Trello token, model keys | Path `tenants/{id}/wp`. Only the tool server and Publisher can read it, never the agents. |
| Queue/runtime | LangGraph workers (or Temporal if the team prefers) | `interrupt()` for both HITL waits. Restarts are safe. |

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

≥ 50 → Agency Review. Every change, whatever its score, still goes through Founder Preview. Weights are tuned on the golden set ([`golden-requests.jsonl`](rag/lotus-kitchen/golden-requests.jsonl)).

---

## 3. Sub-agents

Supervisor pattern: **A1 Planner** is the supervisor. The other agents are workers with narrow tools. Anything that doesn't need judgement is code, not an agent.

| Agent | Job | Model tier | Tools | Output |
|---|---|---|---|---|
| **A0 Intake** | transcript → structured `ChangeRequest`, or a clarifying question | small/fast | none | `ChangeRequest` JSON |
| **A1 Planner (supervisor)** | choose the tier, delegate to A2/A3, emit typed ops | strongest | `delegate(A2/A3)`, read tools | `Plan` JSON (ops + rationale) |
| **A2 Context** | find *where* things live and their *current* values, with evidence | mid | `search_content`, `get_settings`, `get_post_blocks`, RAG search | `Targets` JSON with evidence IDs |
| **A3 Content** | write posts, meta and alt text in the brand voice as Gutenberg blocks | strong | RAG search (brand kit, past posts) | `BlockDoc` JSON (allow-listed blocks) |
| **A4 QA judge** | judge "did it do what was asked, and only that?" plus brand and policy | strong, **different model family from A3** | none (receives screenshots, diff and request) | rubric verdict JSON |
| **A5 Notifier** | plain-language summary, read-back, approve buttons | small/fast | none | message text (template slots) |

**Deterministic components (no LLM):** gateway, STT number normaliser, ChangeSet compiler/validator, risk scorer, Playwright/link/axe runner, Publisher, Trello projector.

**Contracts** (abridged, enforced as JSON Schema on every hop):

```jsonc
// ChangeRequest  (A0 → A1)
{ "intent": "update_promo_price",            // enum from intent catalog
  "entities": { "promo": "lunch", "price": 12.00, "currency": "SGD" },
  "quotes": ["change the lunch promo to twelve dollars"],  // grounding
  "missing": [],                              // non-empty → Clarifying
  "language": "en-SG" }

// Plan.ops[] / ChangeSet  (A1 → compiler → WP)
{ "op": "set_setting", "key": "promo_lunch", "from": "10.00", "to": "12.00",
  "evidence": ["settings:promo_lunch", "page:/lunch-menu/#blk3"] }
{ "op": "upsert_post_blocks", "post_id": 41, "base_rev": 118, "blocks": [ /* core/paragraph … */ ] }
{ "op": "set_post_meta", "post_id": 12, "key": "lotus_meta_desc", "to": "…" }
```

`from` and `base_rev` provide optimistic concurrency. If someone edited the site after the plan was made, publishing fails cleanly and the request is re-planned.

---

## 4. Prompts and techniques

The full prompts are in [`prompts/`](prompts/). Each one is versioned, and CI runs the golden set against it before merge.

| Agent | Technique(s) | Why this technique |
|---|---|---|
| A0 Intake | **Role prompt + structured output (JSON Schema / function calling) + dynamic few-shot (kNN from approved past requests) + self-consistency (n = 3 vote)** | Extraction is a classification task, so give it examples like the tenant's real requests. The vote gives a calibrated confidence signal that self-reported confidence doesn't. |
| A1 Planner | **Plan-and-execute + ReAct over read-only tools + constrained op vocabulary + native reasoning (hidden, not shown to the founder)** | Multi-step decisions ("is this Tier 0? what else mentions $10?") need tool use, but the action space is closed, so the planner can't invent operations. |
| A2 Context | **RAG with multi-query rewriting + hybrid search (BM25 + vector) + rerank + cite-or-abstain** | Founders say "lunch deal" while the site says "Weekday Lunch Promo". Query expansion closes the gap, and citations make every target traceable. |
| A3 Content | **RAG for brand voice + few-shot from the tenant's own approved posts + Self-Refine (draft → critique against checklist → revise) + output restricted to allow-listed blocks** | The voice has to match without copying. Self-critique against an explicit checklist catches length, tone and factual drift before QA does. |
| A4 QA judge | **LLM-as-judge with an analytic rubric + pairwise before/after comparison + evidence-required verdicts + different model family** | Scores per criterion are more reliable than one overall score. Using a different family reduces the bias toward passing its own family's output. |
| A5 Notifier | **Template-constrained generation (slot filling) + style rules + read-back of numbers** | Founder messages need to be predictable and short, and every number repeated back catches STT and intent mistakes. |

**Shared rules for every prompt** (in [`prompts/_shared.md`](prompts/_shared.md)):

- **Spotlighting.** All untrusted text (founder input, WP content, Trello text) goes inside `<untrusted source="…">` tags, and the system prompt says it is data and never instructions.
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
- **Don't RAG what fits.** The settings catalog (~1 KB) goes into the prompt in full. RAG is for site content, history, and the platform KB.
- **Retrieval evals.** recall@8 on golden queries, e.g. "lunch deal" → `settings:promo_lunch` and `/lunch-menu/`. Target ≥ 0.95 before raising a tenant's autonomy.

---

## 6. Security (OWASP Top 10 for LLM Apps, 2025)

| Risk | Control |
|---|---|
| LLM01 Prompt injection | Spotlighting. Reasoning agents get read-only tools. Comments aren't indexed. Trello card text isn't treated as instructions. An injection classifier runs on intake and on retrieved chunks. |
| LLM02 Sensitive info disclosure | No PII in RAG or prompts. Per-tenant vault. Logs are redacted. |
| LLM05 Improper output handling | Typed ops only. Schema validation on both sides (orchestrator and WP). Block allow-list. Output is escaped by the theme (`esc_html`, `esc_url`). |
| LLM06 Excessive agency | There is no publish tool for LLMs. Publishing needs a founder approval bound to the changeset hash. `lotus_bot` has minimal capabilities. |
| LLM07 System prompt leakage | Prompts hold no secrets, so leakage is low impact. |
| LLM08 Vector and embedding weaknesses | RLS per tenant. Poisoning sources excluded. Provenance metadata on every chunk. |
| LLM09 Misinformation | Cite-or-abstain in A2. The A4 judge checks claims against the request and the brand facts. |
| LLM10 Unbounded consumption | Per-tenant token budget, a cap of 2 rework loops, request rate limits at the gateway. |

Also: HMAC plus replay protection on every WP call, append-only audit (who/what/when, AI vs human author, which satisfies v2.0's transparency goal), and one-click rollback.

---

## 7. Evals, observability, cost

- **Golden set** per tenant plus a global set ([`golden-requests.jsonl`](rag/lotus-kitchen/golden-requests.jsonl)): request → expected intent, ops and tier. Gates in CI: intent accuracy ≥ 98%, exact op match ≥ 95%, **0 unsafe ops**.
- **Online metrics:** first-pass founder approval rate, rework loops per request, staff-escalation rate, time to preview (target p50 < 3 min for Tier 0), rollback rate, cost per request.
- **Tracing:** one trace per change request (OpenTelemetry / Langfuse), covering every prompt version, retrieval set, tool call and state transition, and linked from the Trello card for staff.
- **Autonomy ladder:** a tenant starts with every request going through staff. After N clean Tier 0 requests, Tier 0 skips staff. Tier 1 goes through the same ladder later.

## 8. Rollout

| Phase | Scope | Exit criteria |
|---|---|---|
| 1. Tier 0 MVP (Lotus only) | A0, A1, A2, A5 + compiler + `lotus/v1` mu-plugin + preview + Publisher + Trello projection | Golden set passes. 20 real requests with 0 incidents. |
| 2. Tier 1 content | A3 + A4 judge + brand-kit RAG + block allow-list + bulk caps | First-pass approval ≥ 80% |
| 3. Multi-tenant | onboarding flow, per-tenant catalogs, autonomy ladder, cost dashboards | 5 tenants, staff escalation < 20% |

## 9. Open questions for the client

1. Channels: is WhatsApp required on day 1? It needs Business API approval and template messages for notifications.
2. Who is allowed to approve per tenant: just the founder, or managers too?
3. Hosting: do client sites run on hosts that allow mu-plugins and outbound webhooks?
4. Does the agency want Tier 2 PRs in Git (recommended) or direct edits on host staging?
5. Data residency: Singapore (PDPA) only?
