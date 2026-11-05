#!/usr/bin/env bash
# Guided demo of the Lotus pipeline against a local WordPress, one step per Enter.
#
#   pipeline/demo.sh                       # site at http://127.0.0.1:8881
#   PORT=8890 pipeline/demo.sh             # another port
#   LOTUS_DEMO_AUTO=1 pipeline/demo.sh     # no pauses (rehearsal / CI)
#
# Needs PHP 8.0+ with pdo_sqlite, git, curl and Python 3.11+. No pip install: the
# orchestrator runs from source on the standard library. The model is replaced by the
# recorded golden-case answer (--case), so no API key or network is needed once the
# WordPress download is cached.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ORCH="$ROOT/pipeline/orchestrator"
DEV="$ROOT/pipeline/wordpress/dev-env.sh"
REQUEST="${LOTUS_DEMO_REQUEST:-change the lunch promo price to \$12}"
CASE="${LOTUS_DEMO_CASE:-g01}"

step() { printf '\n\033[1m%s\033[0m\n' "$*"; }
note() { printf '  %s\n' "$*"; }
pause() {
  [[ -n "${LOTUS_DEMO_AUTO:-}" ]] && return 0
  printf '\n\033[2m> Enter: %s\033[0m ' "$1"
  read -r _ </dev/tty
}
open_url() {
  note "$1"
  [[ -n "${LOTUS_DEMO_AUTO:-}" ]] && return 0
  if command -v wslview >/dev/null 2>&1; then wslview "$1" >/dev/null 2>&1 || true          # WSL (wslu)
  elif command -v cmd.exe >/dev/null 2>&1; then cmd.exe /c start "" "${1//&/^&}" >/dev/null 2>&1 || true  # WSL fallback
  elif command -v open >/dev/null 2>&1; then open "$1"                                       # macOS
  elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$1" >/dev/null 2>&1 || true
  fi
}
live_price() { curl -fsS "$LOTUS_WP_URL/" | grep -o 'class="price">[^<]*' | head -1 | sed 's/.*>//'; }
redact() { sed -E 's/(--token |token=)[^ ]+/\1<token>/g'; }

PY=""
for candidate in python3.13 python3.12 python3.11 python3; do
  if command -v "$candidate" >/dev/null 2>&1 &&
    "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    PY="$candidate"
    break
  fi
done
[[ -n "$PY" ]] || { echo "Python 3.11+ is required (macOS: brew install python@3.12)" >&2; exit 1; }
lotus() { (cd "$ORCH" && PYTHONPATH="$ORCH/src" "$PY" -m lotus_pipeline "$@"); }

step "Lotus pipeline demo: an SME founder updates their website by message"
"$DEV" up
eval "$("$DEV" env)"
export LOTUS_STATE_DIR="$LOTUS_WP_DIR/demo-state"
mkdir -p "$LOTUS_STATE_DIR"

step "1/6  The live website"
note "Lunch promo today: $(live_price)"
open_url "$LOTUS_WP_URL/"
pause "the founder sends a request"

step "2/6  Founder: \"$REQUEST\""
note "intake -> plan -> typed ops -> risk score -> stage on WordPress -> QA -> message to founder"
OUT="$(lotus demo "$REQUEST" --case "$CASE" --wp "$LOTUS_WP_URL")"
printf '%s\n' "$OUT" | redact
CR="$(printf '%s\n' "$OUT" | sed -nE 's/^Approve: +python -m lotus_pipeline approve (cr_[0-9a-f]+) --token .*/\1/p')"
TOKEN="$(printf '%s\n' "$OUT" | sed -nE 's/^Approve: +python -m lotus_pipeline approve cr_[0-9a-f]+ --token (.*)$/\1/p')"
PREVIEW="$(printf '%s\n' "$OUT" | sed -nE 's/^ *Preview: +(http[^ ]+).*/\1/p')"
if [[ -z "$CR" || -z "$TOKEN" || -z "$PREVIEW" ]]; then
  note "This request stopped before Founder Preview (clarification or agency review), so the demo ends here."
  exit 0
fi
pause "open the founder's preview"

step "3/6  Preview vs live: same page, staged values, signed token (noindex, no-store)"
open_url "$PREVIEW"
note "Live site still shows $(live_price): nothing is published until the founder approves."
pause "try to publish with a forged approval"

FORGED="${TOKEN%?}x"
[[ "$FORGED" == "$TOKEN" ]] && FORGED="${TOKEN%?}y"
step "4/6  Attack: tampered approval token"
lotus approve "$CR" --token "$FORGED" --wp "$LOTUS_WP_URL" 2>&1 | redact || true
note "Live site: $(live_price) (unchanged)"
pause "the founder approves for real"

step "5/6  Founder approves: publish exactly the changeset they previewed (bound by SHA-256)"
lotus approve "$CR" --token "$TOKEN" --wp "$LOTUS_WP_URL" | redact
note "Live site: $(live_price)"
open_url "$LOTUS_WP_URL/"
pause "replay the same approval"

step "     Replay: the same approval cannot be used twice"
lotus approve "$CR" --token "$TOKEN" --wp "$LOTUS_WP_URL" 2>&1 | redact || true
pause "undo the change"

step "6/6  One-click undo"
lotus rollback "$CR" --wp "$LOTUS_WP_URL"
note "Live site: $(live_price)"
note "Audit trail: PYTHONPATH=pipeline/orchestrator/src $PY -m lotus_pipeline audit $CR"
pause "show the golden-set scoreboard"

step "Golden-set regression (recorded model answers + fake WordPress: tests the deterministic layers, not a model)"
(cd "$ORCH" && PYTHONPATH="$ORCH/src" "$PY" -m lotus_pipeline.evals) | sed -n '/^Metrics/,$p'

step "Done. The site is still running at $LOTUS_WP_URL for questions; stop it with: $DEV down"
