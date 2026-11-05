# Demo runbook

How to run the Lotus Kitchen site and the pipeline on a laptop and show them in about five minutes.
Every command below was rehearsed against the local WordPress before this file was written.

## 1. One-time setup (Windows, via WSL)

The scripts are bash, so on Windows they run inside WSL (Ubuntu). That is the same Linux setup they were
tested on. In **PowerShell as Administrator**:

```powershell
wsl --install -d Ubuntu      # reboot if asked, then open "Ubuntu" from the Start menu and create a user
```

In the **Ubuntu** terminal:

```bash
sudo apt update
sudo apt install -y php-cli php-sqlite3 php-mbstring php-xml php-curl git curl python3
git clone https://github.com/nnickahh/lotus-kitchen.git
cd lotus-kitchen
pipeline/wordpress/dev-env.sh up      # first run downloads WordPress 7.1.4 + SQLite drop-in from GitHub, then caches them
```

Clone inside the Ubuntu home folder (`~`), not under `/mnt/c/...`, because symlinks and file speed are much
better there. Open <http://127.0.0.1:8881> in your normal Windows browser: WSL forwards localhost
automatically. `pipeline/demo.sh` opens those tabs in Windows for you (through `cmd.exe`, or `wslview` if you install `wslu`; it isn't in every Ubuntu release).

GitHub doesn't accept your account password for `git clone`. Use a personal access token (Settings → Developer settings → Personal access tokens → classic, `repo` scope) as the password.

macOS works too: `brew install php python@3.12`, then the same `git clone` and `dev-env.sh up`.

It's the Lotus Kitchen theme on a real WordPress install with no MySQL, plus the `lotus/v1` mu-plugin.
Admin is at `/wp-admin`, user `admin`. The password is the `LOTUS_WP_ADMIN_PASSWORD` line in
`/tmp/lotus-wp/lotus.env` (or `$TMPDIR/lotus-wp/lotus.env` if `TMPDIR` is set).

Requirements: PHP 8.0+ with `pdo_sqlite`, git, curl, Python 3.11+ (Ubuntu 24.04 ships PHP 8.3 and
Python 3.12). The orchestrator uses only the standard library, so no `pip install` is needed for the demo.

Stop the site with `pipeline/wordpress/dev-env.sh down`. Wipe it and start fresh with `pipeline/wordpress/dev-env.sh reset`.

## 2. The guided demo (recommended)

```bash
pipeline/demo.sh
```

The script stops after each step and waits for Enter. It opens the browser tabs for you, so you never type
commands in front of the panel.

| Step | What the audience sees |
|---|---|
| 1. Live site | Lunch promo is **$10** |
| 2. Founder request | "change the lunch promo price to $12" goes through intake → plan → typed op → risk 0, Tier 0 → staged. The founder's message also flags the old blog post that still says $10. |
| 3. Preview vs live | The preview tab shows **$12** on the same page through a signed token (noindex, no-store). The live tab still shows **$10**. |
| 4. Attack | A tampered approval token is rejected (`bad signature`). The live site is still $10. |
| 5. Approve | The changeset publishes exactly as previewed, bound by SHA-256. Live shows **$12**. Replaying the same approval is rejected. |
| 6. Undo | One-click rollback, live is back to **$10** |
| Scoreboard | Golden-set gates: 18/18 intent, 14/14 ops, 0 unsafe ops |

`--case g01` replays the recorded model answer for that request. The demo needs no API key and can't fail
because of the venue's wifi. Rehearse without pauses with `LOTUS_DEMO_AUTO=1 pipeline/demo.sh`.

## 3. The same flow by hand

```bash
export PYTHONPATH=$PWD/pipeline/orchestrator/src
eval "$(pipeline/wordpress/dev-env.sh env)"          # LOTUS_WP_URL + both secrets
python3 -m lotus_pipeline demo 'change the lunch promo price to $12' --case g01 --wp "$LOTUS_WP_URL"
python3 -m lotus_pipeline approve <cr_id> --token <token> --wp "$LOTUS_WP_URL"
python3 -m lotus_pipeline rollback <cr_id> --wp "$LOTUS_WP_URL"
python3 -m lotus_pipeline audit <cr_id>
```

Always pass `--wp "$LOTUS_WP_URL"` to `approve` and `rollback` as well. Without it the CLI talks to its
built-in fake site, which has different secrets.

Other runs worth showing:

```bash
pipeline/e2e/run_e2e.sh                               # 74 steps against the real site, 22 of them attacks: all PASS
pipeline/wordpress/tests/run.sh                       # mu-plugin integration suite on real WordPress
(cd pipeline/orchestrator && PYTHONPATH=src python3 -m lotus_pipeline.evals)   # full golden-set scoreboard
```

## 4. Five-minute script

1. **Problem (30 s).** SME founders wait days for an agency to change a price, and giving an AI direct
   write access to their site is scary.
2. **Architecture (1 min).** [`diagrams/1-system-view.png`](diagrams/1-system-view.png). The key line:
   *agents propose, code disposes*. No LLM can publish. The founder approves a hash-bound changeset.
3. **Live demo (2 min).** `pipeline/demo.sh`, steps 1–6.
4. **Security (1 min).** Point at the forged and replayed approvals in the demo. Then the threat model and
   red-team results in the [README](README.md), and the 22 attack steps in
   [`evidence/e2e-output.txt`](evidence/e2e-output.txt).
5. **Honesty and next steps (30 s).** The scoreboard replays recorded model answers. It proves the
   deterministic layers, not model accuracy. Live mode is `--provider anthropic` with `LOTUS_MODEL` and an
   API key. Next would be a live-model eval run, a real Trello board, and multi-tenant isolation.

Likely questions and answers: [`INTERVIEW-QA.md`](INTERVIEW-QA.md).

## 5. If the laptop or the network fails

Everything needed to tell the story without a live run is in the repo:

- [`evidence/`](evidence/): live vs preview screenshots (desktop and mobile) and the full e2e console log
- [`diagrams/`](diagrams/): PNG renders of every architecture diagram
- [`README.md`](README.md): architecture, sub-agents, prompts and techniques, RAG data, security, reference implementation
