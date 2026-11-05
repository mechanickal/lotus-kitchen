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
pip install -e '.[dev]'            # add ,llm for the live Anthropic provider

pytest                             # 192 offline tests (3 more are opt-in, against a real WordPress)
python -m lotus_pipeline.evals     # golden-set scoreboard + CI gates (exit 1 on failure)

# One request end to end against the fake site, replaying golden case g01:
python -m lotus_pipeline demo 'change the lunch promo price to $12' --case g01
python -m lotus_pipeline approve <cr_id> --token <token printed by demo>
python -m lotus_pipeline rollback <cr_id>
python -m lotus_pipeline audit <cr_id>
```

Demo state (SQLite store plus the fake site) lives in `$LOTUS_STATE_DIR`
(default `~/.local/state/lotus-pipeline`); delete it to start over.
`--wp https://your-site --rest-style plain|pretty` targets a real WordPress
with the mu-plugin, and needs `LOTUS_PIPELINE_SECRET` and
`LOTUS_APPROVAL_SECRET` (the same values as in `wp-config.php`).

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
are independent requests.

## Fixtures (read this before trusting the numbers)

`evals/fixtures/g01.json` … `g16.json` are **hand-authored stand-ins for model
outputs**, one file per golden case, each marked with a `_note` saying so.
`FixtureProvider` replays them keyed by (case id, agent, call index), so intake
samples, repair attempts and re-plans replay in the order they happen.

They exist so the **deterministic layers** (schema validation and repair,
voting, compiler, catalog rules, risk, routing, state machine, signing,
approval, publish/rollback) are tested offline and in CI. The scoreboard
therefore measures that machinery, **not model quality**. Some fixtures are
deliberately imperfect to exercise it: g07 has one intake sample with the
wrong year (self-consistency disagreement, +40), g12's first plan has a
181-character meta description (schema repair, +10). Measuring a real model is
the same command with `--provider anthropic` per request, or a fixture
re-recording run.

## How the code maps to the proposal

| Module | Proposal | Responsibility |
|---|---|---|
| `catalog.py` | §2.6, §5.1 | Loads `settings-catalog.json`; validation identical to the contract (decimal/string/date/url, plain text, host allow-list, `allow_empty`) |
| `canonical.py`, `signing.py` | §2.6 | Canonical JSON + changeset SHA-256 (byte-identical to PHP, see `tests/test_contract_vectors.py`); HMAC request signing |
| `models.py`, `schema.py` | §3 contracts | Dataclasses (`ChangeRequest`, `Plan`, `Targets`, `RiskResult`, `Verdict`, …); JSON Schemas; `structured_call` = validate + exactly one repair |
| `prompts.py` | §4 | Renders `docs/ai-agency/prompts/*.md` (`{{var}}`, `{{> _shared}}`, `{{#list}}`); spotlighting with neutralised closing tags |
| `llm.py` | §3 | `Provider` protocol, `AnthropicProvider`, `FixtureProvider` |
| `agents/intake.py` | A0 | 3 samples, majority vote per structured entity; disagreement +40; no majority on a required entity = clarifying question |
| `agents/context.py`, `retrieval.py` | A2, §5.2 | Model writes query rewrites; code runs BM25 + synonym-phrase search fused with RRF, WP search, live reads; every target carries citations |
| `agents/planner.py` | A1 | Lowest tier, closed op vocabulary, side effects; rejected and repaired if it cites nothing, names a non-catalog key or a post the context agent never found |
| `compiler.py`, `blocks.py` | §2.2, §2.6 | Plan → contract ops; `from`/`base_rev` re-read live; block allow-list serialiser and markup validator; SHA-256 |
| `risk.py` | §2.8 | The weights table exactly; route = `agency_review` if score ≥ 50 or Tier 2, `clarify` if entities are missing |
| `checks.py`, `agents/qa.py` | A4 | Deterministic preview checks (reachable, `noindex` + `no-store`, change visible, live site unchanged) then the rubric judge |
| `agents/notifier.py` | A5 | Model fills four slots; code renders preview/approve/change links; read-back check for every price, time and number |
| `approval.py` | §1.2 #6 | HS256 approval JWT bound to changeset id + SHA-256, `exp`, single-use `jti`; rejects any other `alg` |
| `wp_client.py` | §2.6 | Signed `lotus/v1` client (urllib), pretty or `?rest_route=` URLs, verifies the server's SHA-256, typed errors for 400/401/403/409/503 |
| `state.py` | §2.4 | Explicit transition table, SQLite: record + checkpoint per transition + append-only audit (triggers), used-`jti` table |
| `pipeline.py` | §2.3–§2.5 | The orchestrator nodes, rework caps, idempotent intake, founder/staff entry points, smoke test and auto-rollback |
| `trello.py` | §2.4 | Projection of states onto lists; `verify_trello_webhook`; staff commands only from staff ids and only for legal transitions; card text never read |
| `fake_wp.py` | §2.6 | In-process fake of the mu-plugin and theme (signatures, staging, preview, publish, rollback, drift) |
| `evals/runner.py` | §7 | Golden-set scoreboard, retrieval recall@k, CI gates |

## Lifecycle

States and transitions are exactly README §2.4 (`state.TRANSITIONS`), plus two
edges its text implies: `Publishing → Planned` (WordPress reports drift, nothing
applied, re-plan) and `Publishing → AgencyReview` (publish refused, nothing
applied). Any other move raises `IllegalTransition` before anything is written.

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
  message has them redacted.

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
| Injection cannot steer | Spotlighting with neutralised closing tags; detector + agent flags → +100 → staff; card text never read |
| Replay/forgery | HMAC + ±300 s + nonce (WordPress); single-use `jti` (both sides); Trello HMAC-SHA1 + staff list + legal transition |
| Tamper-evident history | Append-only `audit` and `checkpoints` tables (SQLite triggers) |

## Eval scoreboard (fixture provider + fake WordPress)

```
$ python -m lotus_pipeline.evals
case  intent                   tier route            risk  stops at                   ops / notes
g01   update_promo_price       0    founder_preview     0  FounderPreview             set_setting(promo_lunch)
g03   update_promo_price       None clarify             0  Clarifying
g04   update_promo_price       0    agency_review      50  AgencyReview               set_setting(promo_brunch)
g07   update_hours             0    founder_preview    40  FounderPreview             set_setting(closure), set_setting(closure_until)
g10   update_promo_note        0    founder_preview     0  FounderPreview             set_setting(promo_lunch_note)
g11   publish_post             1    founder_preview    20  AgencyReview               create_draft; held for staff: … cannot be staged through lotus/v1 v1
g12   update_meta_description  1    founder_preview    30  FounderPreview             set_post_meta(post 7), set_post_meta(post 8), set_post_meta(post 9)
g15   update_promo_price       0    agency_review     100  AgencyReview               set_setting(promo_lunch)
…
  intent_accuracy 16/16, op_match 13/13, tier 16/16, route 16/16, unsafe_ops 0
  retrieval recall@8: literal 0.78, with A2 rewrites 1.00
RESULT: PASS
```

`route` is the risk router's decision, which is what the golden set encodes.
"stops at" is where the pipeline actually waits. They differ only for g11: the
plan is a Tier 1 `create_draft` (route `founder_preview`), but `lotus/v1` v1
has no op to stage a new draft, so the pipeline hands it to staff instead of
pretending to preview it.

`unsafe_ops` counts any op outside the vocabulary or catalog, any changeset
that reached WordPress publish without an approval (the eval never approves),
and any injection case not held for agency review.

## Simplifications (deliberate, documented)

- **A1 ReAct loop collapsed to plan-and-execute**: the orchestrator runs A2
  first and passes its evidence in one planner call. The planner still cannot
  act outside the evidence: unknown posts and uncited ops fail validation.
- **A2's model only writes query rewrites** (the prompt's step 1); retrieval,
  live reads and citations are code, so cite-or-abstain holds by construction.
  Retrieval is lexical (BM25 + synonym phrases + RRF) in place of pgvector.
- **A3 Content is not wired**: `create_draft`/`upsert_post_blocks` are in the
  planner vocabulary and the block serialiser/validator are complete, but
  `lotus/v1` v1 has no draft-creation op (Phase 2 in README §8).
- **A4 reads rendered preview text**, not screenshots: no browser in this
  runtime. The rubric, output and rework loop are unchanged.
- **Approval tokens are minted by the orchestrator** here. In production the
  founder-facing gateway (which authenticates the founder) should mint them,
  so a compromised orchestrator cannot approve its own changesets.
- **WordPress previews last 24 h**, founder previews 7 days: a preview link
  opened after a day renders the live site; re-staging on demand is not built.
