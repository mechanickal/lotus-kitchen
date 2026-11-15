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

### Which request it sends

Text you type at the "Enter" pauses is ignored: the demo sends a preset request, and by default that's g01.
To show a different one:

```bash
pipeline/demo.sh --list      # the 18 preset founder requests and where each is routed
pipeline/demo.sh g08         # "make the homepage headline 'Winter Warmers' and button say 'Reserve now'"
pipeline/demo.sh g15         # prompt injection: stopped and sent to agency review (risk 100)
pipeline/demo.sh g03         # ambiguous "change the promo to 18": the founder gets a clarifying question
```

Presets replay a recorded model answer for that exact request. They need no API key and can't fail
because of the venue's wifi. Presets routed to `clarify` or `agency_review` stop after step 2 on purpose,
which shows the risk routing. Rehearse without pauses with `LOTUS_DEMO_AUTO=1 pipeline/demo.sh g01`.

### Handy switches

- `pipeline/demo.sh --live` with no message asks you to type one, so `$6` needs no quoting.
- The live site opens in a browser tab only the first time; later runs reuse that tab, and only the new preview
  link opens. On the dev site, open pages reload themselves within about 2 seconds of a publish or an undo
  and show "Site updated", so the price change and the revert appear without pressing refresh
  (`pipeline/wordpress/dev/live-reload.php`; turn it off with `LOTUS_LIVE_RELOAD=0` before `dev-env.sh up`).
  Real sites never get this: visitors see a change on their next page load. `pipeline/demo.sh --no-open` (or `LOTUS_DEMO_OPEN=0`) never opens tabs and just prints links.
- Progress is printed as plain sentences ("understood", "staged on WordPress", "checks passed").
  `LOTUS_DEMO_VERBOSE=1` shows the raw state transitions instead; the CLI's `--brief` flag gives the plain version.

### Your own messages (live model)

Free-form messages need a real model. You need a Claude API key from <https://console.anthropic.com>
(billed per use; one demo request costs cents) and the `anthropic` package in a virtualenv:

```bash
sudo apt install -y python3-venv
python3 -m venv ~/lotus-venv && source ~/lotus-venv/bin/activate
pip install anthropic
export ANTHROPIC_API_KEY=...          # never commit it
export LOTUS_MODEL=...                # a current Claude model id
pipeline/demo.sh --live 'change the brunch promo to $16'
```

Use single quotes around the message: inside double quotes bash turns `$16` into an empty string. Live
answers can vary from run to run, so use presets for the interview itself and keep live mode for "try
your own message" moments.

### Your own messages on a local model (Ollama)

A small model running on your own GPU works too, with no API key, no cost per request and no business data
leaving the laptop. An RTX 4060 laptop GPU has 8 GB of VRAM, which fits 4B models comfortably and 8B models
at 4-bit quantisation. Install Ollama inside WSL (it uses the Windows NVIDIA driver, so check `nvidia-smi`
works in Ubuntu first) and pull one or more models:

```bash
curl -fsSL https://ollama.com/install.sh | sh
ollama pull qwen3:4b          # about 2.5 GB; the best first choice
ollama pull gemma3:4b         # about 3.3 GB
ollama pull phi4-mini         # about 2.5 GB
ollama pull qwen3:8b          # about 5 GB; smarter, slower, still fits in 8 GB
```

Then run the demo against it. No virtualenv or pip install is needed for this mode:

```bash
export LOTUS_PROVIDER=ollama
export LOTUS_MODEL=qwen3:4b
export LOTUS_THINK=false      # Qwen3 thinks before answering by default; off is much faster
export LOTUS_FAST=1           # 1 intake sample instead of 3; simple settings changes skip the LLM judge
pipeline/demo.sh --live 'change the lunch promo price to $6'
```

Each model call prints one progress line. `ollama ps` should show the model at `100% GPU`; if it says CPU,
Ollama is not seeing the GPU. Compare models in one go with the schema probe, which makes one call per
agent and prints the time for each:

```bash
cd pipeline/orchestrator
for m in qwen3:4b gemma3:4b phi4-mini; do echo "== $m"; LOTUS_THINK=$([ $m = qwen3:4b ] && echo false) LOTUS_PROVIDER=ollama LOTUS_MODEL=$m PYTHONPATH=src python3 tools/probe_live_schemas.py; done
```

The probe only shows that a model can produce each schema. To see how well it actually does the job, run
the 18 golden requests through it with the same scoring as the offline evals (about 5 minutes per model):

```bash
LOTUS_MODEL=qwen3:4b LOTUS_THINK=false PYTHONPATH=src python3 -m lotus_pipeline.evals --provider ollama --fast
```

Results measured on the RTX 4060 laptop are in [`docs/HANDOFF.md`](../HANDOFF.md) section 7.

Fast mode makes about 4 model calls per request instead of 7: intake, context, planner and the founder
message. For a Tier 0 settings change, the deterministic preview checks (D1 to D5) take the judge's place;
content changes still go to the LLM judge. Small models follow long prompts less reliably than large ones,
so expect more "which promo?" questions or hand-offs to agency staff on fuzzy messages. The site stays safe
either way, because plain code validates every proposal and the founder approves before anything is
published. Other model families your lecturer suggests work the same way: use any tag from the Ollama
library as `LOTUS_MODEL`.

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
pipeline/e2e/run_e2e.sh                               # 74 steps against the real site, 22 of them attacks: all PASS (75 with --evidence)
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
   API key, or `--provider ollama` for a local model. The same golden set also runs live
   (`evals --provider ollama`): on the laptop GPU the best 4B model gets about half the cases fully right.
   Most misses are refused by the code or sent to staff; the rest show up as a wrong preview the founder
   can reject. Nothing publishes without approval. Next would be a real Trello board and multi-tenant
   isolation.

Likely questions and answers: [`INTERVIEW-QA.md`](INTERVIEW-QA.md).

## 5. If the laptop or the network fails

Everything needed to tell the story without a live run is in the repo:

- [`evidence/`](evidence/): live vs preview screenshots (desktop and mobile) and the full e2e console log
- [`diagrams/`](diagrams/): PNG renders of every architecture diagram
- [`README.md`](README.md): architecture, sub-agents, prompts and techniques, RAG data, security, reference implementation
