# lotus kitchen

warm editorial restaurant wordpress theme with an end-to-end ai agency automation pipeline.

![lotus kitchen live preview](docs/ai-agency/evidence/g01-preview-desktop.png)

## overview

**lotus kitchen** is a production reference implementation of an automated, human-in-the-loop wordpress management pipeline. it demonstrates how an ai agency can safely intake client requests, plan structured site modifications, generate live-site preview tokens, and publish verified updates without ever giving an llm write access to production databases.

the repository houses both the public-facing restaurant wordpress theme and the complete python/php pipeline orchestrator.

## core architecture

### 1. the safety contract: tiered changes
client requests are categorized into distinct risk tiers:
- **settings updates**: operating hours, lunch/dinner promo pricing, phone numbers, addresses, and holiday closure banners. these map directly to typed schema options in `lotus-site-settings.php` and require zero code edits.
- **content updates**: blog announcements and menu item descriptions edited via standard gutenberg blocks.
- **code modifications**: template and css changes, which are strictly routed to human engineers.

### 2. server-side hardening (`pipeline/wordpress/`)
- **hmac-sha256 signed rest api**: every mutation (post, put, patch, delete) must carry an hmac signature computed over timestamp, nonce, method, uri, and payload hash.
- **replay protection**: 5-minute timestamp validity window with single-use nonce checking.
- **bot role separation**: two dedicated api accounts with partitioned secrets: `lotus-stage` (can only write draft changesets) and `lotus-release` (the only identity permitted to publish).
- **attack surface lockdown**: xml-rpc, application passwords, core file editing, plugin installs, and user enumeration are permanently disabled.

### 3. live-site previews without drift
- rather than maintaining an out-of-sync staging server, draft changesets are rendered directly on the live wordpress installation behind signed, expiring 24-hour preview tokens.
- clients review real production rendering before signing off.

### 4. deterministic publisher & rollback
- **hash-bound publishing**: publishing requires a founder approval token cryptographically bound to the exact sha-256 hash of the draft changeset.
- **automatic snapshots**: every release snapshots overwritten state before applying changes, enabling instant one-click rollback if anomalies arise.

### 5. durable multi-agent orchestrator (`pipeline/orchestrator/`)
- **intake agent**: translates ambiguous client chat messages into structured change tickets.
- **planner agent**: maps change tickets to typed rest payloads using settings schemas.
- **qa judge agent**: autonomously inspects rendered page text and layout criteria against the original request evidence.

## repository structure

```
lotus-kitchen/
├── assets/                     # optimized responsive photography and menu artwork
├── docs/                       # complete architectural documentation
│   └── ai-agency/              # v3 architecture spec, sub-agent prompts, and rag data
├── pipeline/                   # deterministic automation engine
│   ├── orchestrator/           # langgraph / sqlite multi-agent workflow runtime
│   ├── wordpress/              # lotus/v1 mu-plugin source, security loader, and tests
│   └── e2e/                    # end-to-end integration and attack test suites
├── front-page.php              # custom editorial home page template
├── functions.php               # theme setup, navigation, and settings hooks
├── header.php / footer.php     # layout components and semantic navigation
├── style.css                   # custom css typography, color schemes, and bento grids
└── readme.md                   # this documentation
```

## local development & test suite

### 1. running the wordpress environment
navigate to the wordpress pipeline directory and initialize the docker environment:
```bash
cd pipeline/wordpress
./setup.sh
```

### 2. running security & attack verification
verify server-side hmac enforcement, nonce rejection, and role privilege boundaries:
```bash
python test_lockdown.py
```

### 3. running the end-to-end orchestrator demo
execute a complete intake-to-publish workflow across simulated client requests:
```bash
cd ../../pipeline/orchestrator
python run_demo.py
```

## license

distributed under the gpl-2.0-or-later license.
