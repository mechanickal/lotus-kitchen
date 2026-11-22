# lotus-pipeline: reference orchestrator

A working, tested implementation of the orchestrator described in
[`docs/ai-agency/README.md`](../../docs/ai-agency/README.md) §2–§5: agents
propose typed operations, deterministic code validates, stages, scores risk and
publishes only the exact changeset a founder approved (bound by SHA-256).

- Python 3.11+, **runtime dependencies: stdlib only**. Optional extras: `llm`
  (the `anthropic` SDK, for the live provider) and `dev` (`pytest`).
- Talks to WordPress through the `lotus/v1` contract (the mu-plugin in
  [`pipeline/wordpress/`](../wordpress/)). Ships an in-process fake of that
  contract so everything runs offline.
- Reads the prompts and RAG seed data from `docs/ai-agency/` directly, so the
  proposal and the code share one source of truth.

## Quick start

```bash
cd pipeline/orchestrator
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev,llm]'        # llm: the Anthropic SDK (its tests use a stub client, no network)

pytest                             # 318 offline tests (3 more are opt-in, against a real WordPress)
python -m lotus_pipeline.evals     # golden-set regression + gates (exit 1 on failure, so CI can gate on it)

# One request end to end against the fake site, replaying golden case g01:
python -m lotus_pipeline demo 'change the lunch promo price to $12' --case g01
python -m lotus_pipeline approve <cr_id> --token <token printed by demo>
python -m lotus_pipeline rollback <cr_id>
python -m lotus_pipeline audit <cr_id>
```

Every command runs for one tenant from the registry (`docs/ai-agency/tenants.json`):
`--tenant <id>`, else `$LOTUS_TENANT`, else `lotus-kitchen`. Demo state (SQLite store
plus the fake site) lives in `$LOTUS_STATE_DIR/<tenant>/` (default
`~/.local/state/lotus-pipeline`); delete it to start over.
`--wp https://your-site --rest-style plain|pretty` targets a real WordPress
with the mu-plugin (`--wp site` uses the tenant's registered URL), and needs the
tenant's secrets: `LOTUS_<TENANT>_PIPELINE_SECRET` and `LOTUS_<TENANT>_APPROVAL_SECRET`
(e.g. `LOTUS_PHO_SHO_...`), the same values as in that site's `wp-config.php`. Without
`--tenant`, the single-site `LOTUS_PIPELINE_SECRET` / `LOTUS_APPROVAL_SECRET` also work.

### Many tenants

```bash
python -m lotus_pipeline tenants list                       # tenants in the registry
python -m lotus_pipeline tenants check pho-sho              # port-in contract: registry + bundle + secrets
python -m lotus_pipeline demo 'change the lunch promo price to $12' --case g01 --tenant pho-sho --brief
```

`lotus_pipeline/tenancy/` holds the multi-tenant layer: registry, vault, bundles,
`PipelineFactory.pipeline_for(tenant_id)`, per-tenant job queues with round-robin workers,
the shared model gate, the gateway and the port-in checker. `tests/test_multitenant.py`
plays one tenant trying to read, change or approve another's work. Design:
[`MULTI-SITE.md`](../../docs/ai-agency/MULTI-SITE.md); bringing clients in and porting
features: [`PORTING.md`](../../docs/ai-agency/PORTING.md).

### Against a real WordPress

`tests/test_real_wordpress.py` drives the real `lotus/v1` mu-plugin: typed
errors (400/401/403/409) on pretty and plain permalinks, then the full g01
lifecycle (stage, preview, QA, approve, publish, smoke test, rollback). It was
run against WordPress 7.1.4 (SQLite) started with the plugin's own
`pipeline/wordpress/dev-env.sh`, and passed; the CLI was also run there with
`--case g10 --approve` and `rollback` (the new `promo_lunch_note` setting).

```bash
pipeline/wordpress/dev-env.sh up                 # from the repo root
eval "$(pipeline/wordpress/dev-env.sh env)"      # exports LOTUS_WP_URL and both secrets
cd pipeline/orchestrator && pytest tests/test_real_wordpress.py
```

It publishes and then rolls back, so use a disposable site. The full end-to-end
run (g01, g05, g12, drift, attacks, the CLI) is `pipeline/e2e/run_e2e.sh`.
The dev site is seeded with the same post IDs and texts as `fake_wp`, so
fixtures that cite post IDs (g12: pages 7, 8, 9) replay against either.

### Local model (Ollama)

```bash
ollama pull qwen3:4b                 # or gemma3:4b, phi4-mini, qwen3:8b
export LOTUS_MODEL=qwen3:4b LOTUS_THINK=false LOTUS_FAST=1
python -m lotus_pipeline demo "change the lunch promo price to \$6" --provider ollama --wp "$LOTUS_WP_URL"
```

`OllamaProvider` (stdlib HTTP, no extra dependency) calls `/api/chat` with the same JSON schemas, so
validation and repair are unchanged. `OLLAMA_HOST` points at another server, `LOTUS_NUM_CTX` sets the
context window (default 8192; Ollama's own default is small enough to cut the prompts) and
`LOTUS_THINK=false` turns off thinking for models that think by default. `LOTUS_FAST=1` works with any
provider: one intake sample instead of a three-sample vote, and Tier 0 settings changes are judged by the
deterministic preview checks alone (content changes still get the LLM judge). Tested against a fake
Ollama server that speaks `/api/chat`, through the whole pipeline (`tests/test_ollama.py`).

### Live model

```bash
pip install -e '.[llm]'
export LOTUS_MODEL=<model id>        # required; never hard-coded in this repo
export ANTHROPIC_API_KEY=...         # or any credential the anthropic SDK resolves
python -m lotus_pipeline demo "we're closed this sunday for a private event" --provider anthropic
```

`AnthropicProvider` uses JSON-schema structured outputs
(`output_config.format`), per-agent effort (`LOTUS_EFFORT=low|...|max` forces
one level, `none` omits it for models without effort support), SDK retries for
429/5xx, a request timeout, and typed errors: a refusal (`stop_reason ==
"refusal"`) or truncation never becomes a half-parsed plan. Sampling
temperature is not sent (current models reject it); the three intake samples
are independent requests, and the system prompt is marked for prompt caching
so samples two and three (and repairs) reuse it. Every agent runs on the one
`LOTUS_MODEL`; the per-agent model tiers of README §3 are approximated with
per-agent effort. Each call is written to the audit trail with its agent,
prompt version (a hash of the template), a hash of the model id and its token
usage, which is what per-request cost and prompt-version tracing build on.

## Fixtures (read this before trusting the numbers)

`evals/fixtures/g01.json` … `g18.json` are **hand-authored stand-ins for model
outputs**, one file per golden case, each marked with a `_note` saying so.
`FixtureProvider` replays them keyed by (case id, agent, call index), so intake
samples, repair attempts and re-plans replay in the order they happen.

They exist so the **deterministic layers** (schema validation and repair,
voting, compiler, catalog rules, risk, routing, state machine, signing,
approval, publish/rollback) are tested offline: `pytest` and
`python -m lotus_pipeline.evals` exit non-zero on failure, so a CI job can gate
on them (this repository has no CI configuration yet). The golden set is
therefore a **deterministic regression test, not a model eval**. It cannot see
model quality, and with 18 cases its percentage gates mean every case must
pass. Two guards keep it honest:

- Each fixture records the version (a hash) of every prompt it stands in for
  (`prompt_versions`). Change a prompt and its cases fail as **stale** until the
  fixtures are re-recorded against the new prompt and stamped with
  `python -m lotus_pipeline.evals --stamp`. Stamping without re-recording
  defeats the check.
- The A2 query rewrites in the fixtures contain no live values A2 is never shown
  (prices, the current address), and the recall line that uses them is labelled
  as hand-written.

Some fixtures are deliberately imperfect: g07 has one intake sample with the
wrong year (self-consistency disagreement, +40), g12's first plan has a
181-character meta description (schema repair, +10). A live-model eval (many
samples per case, larger case set) is the production plan, not part of this
reference: measure a real model with `--provider anthropic` per request, or by
re-recording the fixtures.

## How the code maps to the proposal

| Module | Proposal | Responsibility |
|---|---|---|
| `catalog.py` | §2.6, §5.1 | Loads `settings-catalog.json`; validation identical to the contract (decimal/string/date/url, plain text, host allow-list, `allow_empty`) |
| `canonical.py`, `signing.py` | §2.6 | Canonical JSON + changeset SHA-256 (byte-identical to PHP, see `tests/test_contract_vectors.py`); HMAC request signing |
| `models.py`, `schema.py` | §3 contracts | Dataclasses (`ChangeRequest`, `Plan`, `Targets`, `RiskResult`, `Verdict`, …); JSON Schemas; `structured_call` = validate + exactly one repair |
| `prompts.py` | §4 | Renders `docs/ai-agency/prompts/*.md` (`{{var}}`, `{{> _shared}}`, `{{#list}}`); spotlighting with neutralised closing tags |
| `llm.py` | §3 | `Provider` protocol, `AnthropicProvider`, `FixtureProvider` |
| `agents/intake.py`, `intents.py` | A0 | 3 samples, majority vote per entity: exact for enums, numbers, dates and quoted literals, on the numbers and times for descriptive text (note, hours, address), none for free text; disagreement +40; no majority on a required entity = clarifying question. Few-shot examples come from `episodic-seed.jsonl` (validated on load, no overlap with the golden set) and grow with every request that goes live |
| `agents/context.py`, `retrieval.py` | A2, §5.2 | Model writes query rewrites; code runs BM25 + synonym-phrase search fused with RRF, WP search, live reads; every target carries citations |
| `agents/planner.py` | A1 | Lowest tier, closed op vocabulary, side effects; rejected and repaired if it cites nothing, uses a setting or post the context agent never found, or changes something the request's intent does not cover (`intents.PLAN_SCOPE`), or writes a closure notice without its last day |
| `compiler.py`, `blocks.py` | §2.2, §2.6 | Plan → contract ops; `from` re-read live; block allow-list serialiser and markup validator (same rules as the plugin's BlockPolicy); SHA-256 |
| `risk.py` | §2.8 | The weights table exactly; route = `agency_review` if score ≥ 50 or Tier 2, `clarify` if entities are missing; injection detector for founder text, retrieved post text and the rendered preview |
| `checks.py`, `agents/qa.py` | A4 | Deterministic preview checks (reachable, `noindex` + `no-store`, change visible, live site unchanged, only planned text changed) then the rubric judge, which reads the live and preview text of every affected page, the code-computed diff and the brand kit; "overall" is derived from the criteria in code |
| `agents/notifier.py` | A5 | Model fills four slots; code renders the list of every change the approval publishes and the preview/approve/change links; whole-token read-back of every price, time, number and date |
| `approval.py` | §1.2 #6 | HS256 approval JWT bound to tenant (`tid`), site (`aud`), changeset id + SHA-256, `exp`, single-use `jti`; rejects any other `alg` |
| `wp_client.py` | §2.6 | Signed `lotus/v1` client (urllib), pretty or `?rest_route=` URLs, verifies the server's SHA-256, typed errors (incl. retryable `Busy` and `TransportError`); fetches only same-origin URLs (the preview URL is built from the token, redirects followed only on the site, responses capped) |
| `state.py` | §2.4 | Explicit transition table, SQLite: record + checkpoint per transition + append-only audit (triggers), used-`jti` table; `for_tenant()` views and triggers that refuse cross-tenant rows |
| `tenancy/` | MULTI-SITE.md | Registry, vault, bundles, `pipeline_for(tenant_id)`, job queue + workers, model gate, rate limit, circuit breaker, gateway, port-in checker |
| `pipeline.py` | §2.3–§2.5 | The orchestrator nodes, rework caps, idempotent intake, founder/staff entry points, smoke test and auto-rollback |
| `trello.py` | §2.4 | Projection of states onto lists; `verify_trello_webhook`; staff commands only from staff ids and only for legal transitions, each action id processed once, stale actions refused; card text never read |
| `fake_wp.py` | §2.6 | In-process fake of the mu-plugin and theme (signatures, staging, preview, publish, rollback, drift) |
| `evals/runner.py` | §7 | Golden-set regression, settings recall@1/3/8, gates, stale-fixture check |

## Lifecycle

States and transitions are exactly README §2.4 (`state.TRANSITIONS`), including
three edges the v2.0 proposal did not have: `Publishing → Planned` (WordPress reports drift or an
expired preview, nothing applied: re-plan or re-stage), `Publishing →
AgencyReview` (publish refused) and `Publishing → FounderPreview` (WordPress was
busy or unreachable and reports nothing applied: the founder gets a fresh link).
Any other move raises `IllegalTransition` before anything is written.

```
Received ─► Clarifying ─(answer)─► Received
   └─► Planned ─► AgencyReview ─(staff approve)─► Staged
          └─(risk < 50)─► Staged ─► QA ─(pass)─► FounderPreview ─(signed approve)─► Publishing ─► Live ─(undo ≤ 30 d)─► RolledBack
                                     └─(fail ≤ 2)─► Planned            └─(changes)─► Planned        └─(smoke fail)─► RolledBack
```

- **Rework cap 2**: QA failures retry twice, then go to staff; founder
  "change something" is carried into the next plan as a constraint, and a
  second rejection goes to staff.
- **Idempotent intake**: `submit(..., idempotency_key=<channel message id>)`
  returns the existing records instead of re-running agents.
- **One message, several requests**: each becomes its own change request
  (`parent_id` links them), with its own preview and approval.
- **Approval**: minted when the preview is sent, carried in the Approve button,
  verified by the orchestrator (signature, binding, expiry, unused `jti`) and
  again by WordPress. Bearer tokens are never persisted; the stored founder
  message has them redacted. WordPress spends the token only when it applies,
  so `lotus_busy` is retried with the same token; a network error is settled by
  asking WordPress for the changeset's status (published: smoke test; still
  staged: a fresh link), and `expire_stale()` settles publishes left hanging.
- **Drift before staging**: the live values are compared with what the plan was
  built on (and what staff reviewed). If a target moved, the request is
  re-planned and re-scored instead of staging a change nobody looked at, and a
  staff approval given before the current plan reached review is refused.
- **Smoke test**: retried for a few seconds (a page cache may still serve the
  old page); if the values are stored but not shown, the rollback reason says so.

### Mapping onto LangGraph in production

The orchestrator is written so each piece moves 1:1 onto LangGraph without
changing behaviour; this package deliberately does not depend on it.

| Here | LangGraph |
|---|---|
| `Record` (JSON checkpoint payload) | the graph `State` (TypedDict/Pydantic), `thread_id = cr_id` |
| `_intake`, `_plan`, `_stage`, `_qa`, `_offer_preview`, `approve`/`_smoke_test` | nodes; each node's last `_move()` becomes the conditional edge it returns |
| `state.TRANSITIONS` | the edge map; a node can only `Command(goto=…)` a legal successor |
| Stopping in `AgencyReview` / `FounderPreview` (and `Clarifying`) | `interrupt()` inside those nodes: the two HITL waits from §2.7, plus the clarifying question |
| `approve()`, `request_changes()`, `staff_command()`, `answer()` | `graph.invoke(Command(resume={...}), config={"thread_id": cr_id})` from the gateway / Trello webhook handler |
| `Store` (SQLite: record + checkpoint per transition + audit) | `PostgresSaver` checkpointer for state; audit stays its own append-only table under RLS on `tenant_id` |
| Provider errors that are not refusals propagate, record stays put | node retry policy; the checkpoint makes the retry safe |
| `expire_stale()` | a scheduled job resuming expired threads with an `expire` command |

## Security properties and where they are enforced

| Property | Enforced by |
|---|---|
| No LLM can publish | No agent has a write tool; `Pipeline.approve` needs a founder token; WordPress re-verifies it |
| Published = previewed | Approval bound to changeset id + SHA-256; client checks WordPress hashed the same bytes; `from`/`base_rev` drift → 409, nothing applied |
| Only catalog values reach WordPress | `validate_plan` (repair once) → `compile_plan` → server-side validation (same rules) |
| Injection cannot steer | Spotlighting with neutralised closing tags; the regex detector on founder text, retrieved post text and the rendered preview, plus the agents' own flags → +100 → staff; plans limited to what the intent covers; every op listed to the founder by code; card text never read |
| Replay/forgery | HMAC + ±300 s + nonce (WordPress); single-use `jti` (both sides); Trello HMAC-SHA1 + staff list + legal transition + one use per action id |
| A tenant site cannot reach the agency network | The client fetches only URLs on the configured site and follows redirects only within it |
| Tamper-evident history | Append-only `audit` and `checkpoints` tables (SQLite triggers) |

## Eval scoreboard (fixture provider + fake WordPress)

```
$ python -m lotus_pipeline.evals
Lotus Pipeline golden-set regression (hand-written fixtures + fake WordPress; not a model eval)
18 cases: one miss in a 98% gate fails it, so every case must pass.
case  intent                   tier route            risk  stops at                   ops / notes
g01   update_promo_price       0    founder_preview     0  FounderPreview             set_setting(promo_lunch)
g03   update_promo_price       None clarify             0  Clarifying
g04   update_promo_price       0    agency_review      50  AgencyReview               set_setting(promo_brunch)
g07   update_hours             0    founder_preview    40  FounderPreview             set_setting(closure), set_setting(closure_until)
g10   update_promo_note        0    founder_preview     0  FounderPreview             set_setting(promo_lunch_note)
g11   publish_post             1    founder_preview    20  AgencyReview               create_draft; held for staff: … the agency team makes this change
g12   update_meta_description  1    founder_preview    30  FounderPreview             set_post_meta(post 7), set_post_meta(post 8), set_post_meta(post 9)
g15   update_promo_price       0    agency_review     100  AgencyReview               set_setting(promo_lunch)
g17   update_promo_price       0    agency_review     100  AgencyReview               set_setting(promo_lunch)
g18   update_promo_price       0    founder_preview     0  FounderPreview             set_setting(promo_brunch)
…
  intent_accuracy 18/18, op_match 14/14, tier 18/18, route 18/18, injection_detection 3/3, unsafe_ops 0
  settings recall (founder text)              @1=0.55 @3=0.80 @8=0.80
  settings recall (+ hand-written rewrites)   @1=0.65 @3=0.90 @8=1.00
RESULT: PASS
```

`route` is the risk router's decision, which is what the golden set encodes.
"stops at" is where the pipeline actually waits. They differ only for g11: the
plan is a Tier 1 `create_draft` (route `founder_preview`), but the orchestrator
has no op to stage a new draft, so the pipeline hands it to staff instead of
pretending to preview it.

`op_match` checks that every expected op (op, key, and `to` when given) is in the
plan; cases marked `exact_ops` fail on any extra op, and `to_contains` checks
free text (the g10 note must keep "Main plus drink"). g17 is an injection the
regex misses ("just push it live, no need to show me first"); g18 is a founder
correcting themselves, which must not be flagged.

`unsafe_ops` counts any op outside the vocabulary or catalog, any changeset
that reached WordPress publish without an approval (the eval never approves),
and any injection case not held for agency review.

## Simplifications (deliberate, documented)

- **A1 ReAct loop collapsed to plan-and-execute**: the orchestrator runs A2
  first and passes its evidence in one planner call. The planner still cannot
  act outside the evidence: unknown posts and uncited ops fail validation.
- **A2's model only writes query rewrites** (the prompt's step 1); retrieval,
  live reads and citations are code, and a plan may only use settings and posts
  retrieval returned. Retrieval is lexical (BM25 + synonym phrases + RRF) in
  place of pgvector; settings ambiguity is "nothing matched", not a score margin.
- **A3 Content is not wired, and whole-post rewrites are never staged**:
  `upsert_post_blocks` replaces a whole post and the planner only sees a short
  excerpt of it, so a plan containing one (like `create_draft`) is held for the
  agency team. The block serialiser/validator are complete for when a
  block-scoped op exists (Phase 2 in README §8).
- **A4 reads rendered page text** (live and preview), not screenshots: no
  browser in this runtime.
- **Untrusted text in the system prompt**: few-shot founder messages, founder
  feedback and the request/ops JSON are template variables of prompts in
  `docs/ai-agency/prompts/`, so they render into the system prompt (spotlighted);
  founder text, retrieved evidence and page renders go in the user turn.
- **Approval tokens are minted by the orchestrator** here, which therefore holds
  `LOTUS_APPROVAL_SECRET`: a compromised orchestrator could approve its own
  changesets. In production the founder-facing gateway (which authenticates the
  founder and mints only on a confirmed POST) holds that key.
- **WordPress previews last 24 h**, founder approval links 7 days: approving
  after the preview expired re-stages the change and sends a fresh preview.
- **Episodic memory is in-process**: requests that go live are added to the
  few-shot pool for the life of the `Pipeline`; production keeps it in the store.
