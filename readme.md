# lotus kitchen

warm editorial restaurant wordpress theme with an end-to-end ai agency automation pipeline.

![lotus kitchen live preview](docs/ai-agency/evidence/g01-preview-desktop.png)

## overview

**lotus kitchen** is a tested reference implementation of a human-in-the-loop wordpress update pipeline. it shows how an ai agency can take a founder's request in plain english, plan a typed site change, show the founder a private preview on the real site, and publish only what the founder approved, without ever giving an llm write access to the live site.

the repository holds the restaurant wordpress theme (at the root), the `lotus/v1` wordpress mu-plugin and the python orchestrator. what is built, what is tested and what is still planned is listed in [`docs/ai-agency/README.md`](docs/ai-agency/README.md) and [`docs/HANDOFF.md`](docs/HANDOFF.md).

![architecture](docs/ai-agency/diagrams/lotus-architecture.png)

many separate client sites on one shared pipeline: the core is built (tenant registry, per-site secrets, isolated data, per-tenant queues), see [`docs/ai-agency/MULTI-SITE.md`](docs/ai-agency/MULTI-SITE.md). bringing a new or migrated client in, and porting features onto it: [`docs/ai-agency/PORTING.md`](docs/ai-agency/PORTING.md).

## core architecture

### 1. the safety contract: tiered changes
client requests are sorted into tiers, and the planner picks the lowest one that does the job:
- **tier 0, settings**: lunch and brunch promo prices and notes, opening hours, closure notices (with an end date), address, homepage headline and booking button. these are typed settings defined in the theme's `lotus_defaults()` (`functions.php`) and validated against [`settings-catalog.json`](docs/ai-agency/rag/lotus-kitchen/settings-catalog.json), so they need no code edits.
- **tier 1, content**: page and post content as allow-listed gutenberg blocks, and seo meta descriptions.
- **tier 2, code**: template and css changes, always routed to human engineers.

### 2. server-side hardening (`pipeline/wordpress/`)
- **hmac-sha256 signed rest api**: every `lotus/v1` request except the public preview carries a signature over method, route, timestamp, nonce and the sha-256 of the body.
- **replay protection**: a 5-minute timestamp window and single-use nonces.
- **least privilege, two secrets**: signed requests run as one low-privilege `lotus_bot` user that can edit posts and pages but cannot publish them, manage options or install anything. publishing a changeset also needs a founder approval token signed with a separate secret, so the pipeline secret alone cannot publish.
- **settings lock and tamper detection**: the managed settings can only change through an approved changeset (direct `update_option` writes are blocked and logged), and an hourly integrity check flags database edits made around the plugin.
- **attack surface reduction**: xml-rpc answers no methods, the theme and plugin file editors and installs are removed, application passwords are limited to an allow-list, and anonymous rest user listing is hidden. each switch can be turned off by a constant. `?author=N` and the login form still reveal usernames; that residual risk is documented.

### 3. live-site previews without drift
- instead of a separate staging server that drifts, staged changesets render on the real site behind private preview tokens that expire after 24 hours (stored only as hashes, served `noindex` and `no-store`).
- the founder reviews the real rendering before approving.

### 4. deterministic publisher and rollback
- **hash-bound publishing**: publishing requires a single-use founder approval token bound to the exact sha-256 of the staged changeset.
- **snapshots and undo**: every publish snapshots the values it overwrites, a smoke test after publishing rolls back automatically on failure, and the founder can undo a change in one step.

### 5. orchestrator and agents (`pipeline/orchestrator/`)
a python state machine (sqlite checkpoints and an append-only audit trail, designed to map onto langgraph) drives each request through these agents:
- **intake agent**: turns the founder's message into a structured change request, and asks when something is unclear.
- **context agent**: finds where the subject lives on the site and its current value.
- **planner agent**: proposes the smallest safe change as typed operations, which plain code compiles and validates against the settings catalog.
- **qa judge agent**: checks the rendered text of the preview against the request with a rubric, after the deterministic preview checks. it cannot judge layout, so the founder's own review of the preview covers that.
- **notifier agent**: writes the founder's message; code adds the links and the list of exact changes.

agents run on claude through the anthropic api, on small local models through ollama (qwen3, gemma 3, phi-4 mini), or on recorded answers offline.

## repository structure

```
lotus-kitchen/
├── assets/                     # illustrated hero and menu artwork (drawn in code) and credits
├── docs/
│   ├── HANDOFF.md              # how to set up, run and continue the project locally
│   └── ai-agency/              # architecture proposal, agent prompts, rag data, diagrams, evidence
├── pipeline/
│   ├── orchestrator/           # python state machine, agents, compiler, risk router, evals, tenancy/
│   ├── wordpress/              # lotus/v1 mu-plugin, dev environment and integration tests
│   ├── e2e/                    # end-to-end run against a real local wordpress, incl. attack cases
│   └── demo.sh                 # guided interview demo
├── front-page.php              # editorial home page template
├── functions.php               # theme setup, typed settings and their defaults
├── header.php / footer.php     # layout and navigation
├── style.css                   # theme styles, palette and dark mode
└── readme.md                   # this documentation
```

## local development and tests

run these inside wsl or linux. full setup steps are in [`docs/HANDOFF.md`](docs/HANDOFF.md).

### 1. running the wordpress environment
wordpress 7.1.4 on sqlite (no mysql or docker needed), with the theme and plugin linked in:
```bash
pipeline/wordpress/dev-env.sh up        # http://127.0.0.1:8881
```

### 2. running the security and integration tests
signing, replay protection, the settings lock, hardening and the full api against a real local wordpress:
```bash
pipeline/wordpress/tests/run.sh
```

### 3. running the demo and the end-to-end suite
```bash
pipeline/demo.sh                        # guided demo on recorded model answers
pipeline/demo.sh --list                 # the 18 preset founder requests
python -m lotus_pipeline tenants list   # (from pipeline/orchestrator, PYTHONPATH=src) the tenants in the registry
pipeline/e2e/run_e2e.sh                 # 75 steps against the real site, 23 of them attacks (76 with --evidence)
```

### 4. running the orchestrator tests and evals
```bash
cd pipeline/orchestrator
python -m pytest
PYTHONPATH=src python -m lotus_pipeline.evals
PYTHONPATH=src python -m lotus_pipeline.evals --provider ollama --fast   # same golden set on a live local model
```

## license

distributed under the gpl-2.0-or-later license.
