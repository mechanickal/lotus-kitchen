#!/usr/bin/env bash
# Guided demo of the Lotus pipeline against a local WordPress, one step per Enter.
#
#   pipeline/demo.sh                       # site at http://127.0.0.1:8881
#   PORT=8890 pipeline/demo.sh             # another port
#   pipeline/demo.sh --list                # the 18 preset founder requests
#   pipeline/demo.sh g05                   # run preset g05 ("we're closed this sunday ...")
#   pipeline/demo.sh --live                # real model: type the founder message when asked
#   pipeline/demo.sh --live 'any message'  # or give it up front (single quotes keep "$6" intact)
#                                          # LOTUS_PROVIDER=ollama (local, e.g. qwen3:4b) or anthropic (default;
#                                          # needs ANTHROPIC_API_KEY and the anthropic package), plus LOTUS_MODEL
#   pipeline/demo.sh --no-open             # never open browser tabs, only print the links
#   LOTUS_DEMO_VERBOSE=1 pipeline/demo.sh  # raw state transitions instead of plain sentences
#   LOTUS_DEMO_AUTO=1 pipeline/demo.sh     # no pauses (rehearsal / CI)
#
# Needs PHP 8.0+ with pdo_sqlite, git, curl and Python 3.11+. Preset mode needs no pip
# install and no API key: the orchestrator runs from source on the standard library and
# the model is replaced by the recorded answer for that preset request.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ORCH="$ROOT/pipeline/orchestrator"
DEV="$ROOT/pipeline/wordpress/dev-env.sh"
GOLDEN="$ROOT/docs/ai-agency/rag/lotus-kitchen/golden-requests.jsonl"
CASE="${LOTUS_DEMO_CASE:-g01}"
LIVE=""
REQUEST=""
OPEN=1
[[ "${LOTUS_DEMO_OPEN:-1}" == 0 ]] && OPEN=""
while (($#)); do
  case "$1" in
    --list|-l) LIST=1 ;;
    --live) LIVE=1; if (($# > 1)) && [[ "$2" != --* ]]; then REQUEST="$2"; shift; fi ;;
    --no-open) OPEN="" ;;
    -h|--help) sed -n '2,19p' "$0"; exit 0 ;;
    *) CASE="$1" ;;
  esac
  shift
done
BRIEF=(--brief)
[[ -n "${LOTUS_DEMO_VERBOSE:-}" ]] && BRIEF=()

step() { printf '\n\033[1m%s\033[0m\n' "$*"; }
note() { printf '  %s\n' "$*"; }
pause() {
  [[ -n "${LOTUS_DEMO_AUTO:-}" ]] && return 0
  printf '\n\033[2m> Enter: %s\033[0m ' "$1"
  read -r _ </dev/tty
}
open_url() {
  note "$1"
  [[ -n "${LOTUS_DEMO_AUTO:-}" || -z "$OPEN" ]] && return 0
  if command -v wslview >/dev/null 2>&1; then wslview "$1" >/dev/null 2>&1 || true          # WSL (wslu)
  elif command -v cmd.exe >/dev/null 2>&1; then cmd.exe /c start "" "${1//&/^&}" >/dev/null 2>&1 || true  # WSL fallback
  elif command -v open >/dev/null 2>&1; then open "$1"                                       # macOS
  elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$1" >/dev/null 2>&1 || true
  fi
}
# The live site opens in a tab only the first time per WordPress install; later runs reuse that tab.
open_live_once() {
  local marker="$LOTUS_WP_DIR/.demo-live-tab-opened"
  if [[ -f "$marker" ]]; then
    note "$LOTUS_WP_URL/  (use the tab you already have open)"
  else
    open_url "$LOTUS_WP_URL/"
    [[ -z "${LOTUS_DEMO_AUTO:-}" && -n "$OPEN" ]] && touch "$marker"
  fi
  return 0
}
# The dev site reloads open pages after a publish or an undo unless LOTUS_LIVE_RELOAD=0.
if [[ "${LOTUS_LIVE_RELOAD:-1}" == 0 ]]; then TAB_NOTE="Refresh your live site tab to see it."; else TAB_NOTE="Your live site tab updates by itself."; fi
live_price() { curl -fsS "$LOTUS_WP_URL/" | grep -o 'class="price">[^<]*' | head -1 | sed 's/.*>//'; }
redact() { sed -E 's/(--token |token=)[^ ]+/\1<token>/g'; }

PY=""
# An activated virtualenv (e.g. the one holding the anthropic package for --live) wins.
for candidate in ${VIRTUAL_ENV:+"$VIRTUAL_ENV/bin/python"} python3.13 python3.12 python3.11 python3; do
  if command -v "$candidate" >/dev/null 2>&1 &&
    "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    PY="$candidate"
    break
  fi
done
[[ -n "$PY" ]] || { echo "Python 3.11+ is required (macOS: brew install python@3.12)" >&2; exit 1; }
lotus() { (cd "$ORCH" && PYTHONPATH="$ORCH/src" "$PY" -m lotus_pipeline "$@"); }
golden() { "$PY" -c 'import json,sys
for line in open(sys.argv[1], encoding="utf-8"):
    d = json.loads(line)
    if sys.argv[2] == "--list": print("  %s  %-16s %s" % (d["id"], d["expect"].get("route"), d["input"]))
    elif d["id"] == sys.argv[2]: print(d["input"]); break' "$GOLDEN" "$1"; }

if [[ -n "${LIST:-}" ]]; then
  echo "Preset founder requests (run one with: pipeline/demo.sh <id>)"
  echo "  id   expected route   request"
  golden --list
  echo
  echo "founder_preview runs all 6 steps; clarify and agency_review stop at step 2 by design (risk routing)."
  exit 0
fi
if [[ -n "$LIVE" ]]; then
  PROVIDER="${LOTUS_PROVIDER:-anthropic}"
  [[ -n "${LOTUS_MODEL:-}" ]] || { echo "--live needs LOTUS_MODEL set (see docs/ai-agency/DEMO.md)" >&2; exit 1; }
  case "$PROVIDER" in
    ollama)
      OLLAMA_URL="${OLLAMA_HOST:-http://127.0.0.1:11434}"
      [[ "$OLLAMA_URL" == http* ]] || OLLAMA_URL="http://$OLLAMA_URL"
      OLLAMA_URL="${OLLAMA_URL/0.0.0.0/127.0.0.1}"
      curl -fsS --max-time 5 "$OLLAMA_URL/api/tags" >/dev/null ||
        { echo "cannot reach Ollama at $OLLAMA_URL: start it with 'ollama serve' (see docs/ai-agency/DEMO.md)" >&2; exit 1; }
      ;;
    anthropic)
      [[ -n "${ANTHROPIC_API_KEY:-}" ]] ||
        { echo "--live with anthropic needs ANTHROPIC_API_KEY set (see docs/ai-agency/DEMO.md)" >&2; exit 1; }
      "$PY" -c 'import anthropic' 2>/dev/null ||
        { echo "--live needs the anthropic package for $PY (see docs/ai-agency/DEMO.md)" >&2; exit 1; }
      ;;
    *) echo "LOTUS_PROVIDER must be ollama or anthropic, not '$PROVIDER'" >&2; exit 1 ;;
  esac
  MODEL_ARGS=(--provider "$PROVIDER")
else
  REQUEST="${LOTUS_DEMO_REQUEST:-$(golden "$CASE")}"
  [[ -n "$REQUEST" ]] || { echo "unknown preset '$CASE'; see: pipeline/demo.sh --list" >&2; exit 1; }
  MODEL_ARGS=(--case "$CASE")
fi

step "Lotus pipeline demo: an SME founder updates their website by message"
"$DEV" up
eval "$("$DEV" env)"
export LOTUS_STATE_DIR="$LOTUS_WP_DIR/demo-state"
mkdir -p "$LOTUS_STATE_DIR"

step "1/6  The live website"
note "Lunch promo today: $(live_price)"
open_live_once
if [[ -n "$LIVE" && -z "$REQUEST" ]]; then
  [[ -n "${LOTUS_DEMO_AUTO:-}" ]] && { echo "LOTUS_DEMO_AUTO needs the message: pipeline/demo.sh --live 'message'" >&2; exit 1; }
  while [[ -z "${REQUEST// /}" ]]; do
    printf '\n\033[1mType the founder message and press Enter:\033[0m '
    read -r REQUEST </dev/tty
  done
elif [[ -n "$LIVE" ]]; then
  pause "the founder sends the request"
else
  pause "the founder sends preset $CASE (to type your own message, run: pipeline/demo.sh --live)"
fi

step "2/6  Founder: \"$REQUEST\""
note "intake -> plan -> typed ops -> risk score -> stage on WordPress -> QA -> message to founder"
[[ -n "$LIVE" ]] && note "live model ($PROVIDER, $LOTUS_MODEL): several calls in a row, one progress line each${LOTUS_FAST:+ (fast mode)}"
OUT="$(lotus demo "$REQUEST" "${MODEL_ARGS[@]}" --wp "$LOTUS_WP_URL" "${BRIEF[@]}")"
printf '%s\n' "$OUT" | redact
# One founder message can hold several requests (e.g. headline + button): each gets its own
# change request, preview and approval token.
mapfile -t CRS < <(printf '%s\n' "$OUT" | sed -nE 's/^Approve: +python -m lotus_pipeline approve (cr_[0-9a-f]+) --token .*/\1/p')
mapfile -t TOKENS < <(printf '%s\n' "$OUT" | sed -nE 's/^Approve: +python -m lotus_pipeline approve cr_[0-9a-f]+ --token (.*)$/\1/p')
mapfile -t PREVIEWS < <(printf '%s\n' "$OUT" | sed -nE 's/^ *Preview: +(http[^ ]+).*/\1/p')
if (( ${#CRS[@]} == 0 || ${#CRS[@]} != ${#TOKENS[@]} || ${#PREVIEWS[@]} == 0 )); then
  note "Stopped before the founder preview on purpose (the reason is printed above): it needs the founder's"
  note "answer or agency staff. Nothing was published. Try another request: pipeline/demo.sh --list"
  exit 0
fi
(( ${#CRS[@]} > 1 )) && note "This message became ${#CRS[@]} separate change requests, each previewed and approved on its own."
pause "open the founder's preview"

step "3/6  Preview vs live: same page, staged values, signed token (noindex, no-store)"
for url in "${PREVIEWS[@]}"; do open_url "$url"; done
note "Live site is unchanged (lunch promo still $(live_price)): nothing is published until the founder approves."
pause "try to publish with a forged approval"

FORGED="${TOKENS[0]%?}x"
[[ "$FORGED" == "${TOKENS[0]}" ]] && FORGED="${TOKENS[0]%?}y"
step "4/6  Attack: tampered approval token"
lotus approve "${CRS[0]}" --token "$FORGED" --wp "$LOTUS_WP_URL" "${BRIEF[@]}" 2>&1 | redact || true
note "Rejected: nothing published (lunch promo still $(live_price))."
pause "the founder approves for real"

step "5/6  Founder approves: publish exactly the changeset they previewed (bound by SHA-256)"
for i in "${!CRS[@]}"; do lotus approve "${CRS[$i]}" --token "${TOKENS[$i]}" --wp "$LOTUS_WP_URL" "${BRIEF[@]}" | redact; done
note "Live site updated (lunch promo now $(live_price)). $TAB_NOTE"
pause "replay the same approval"

step "     Replay: the same approval cannot be used twice"
lotus approve "${CRS[0]}" --token "${TOKENS[0]}" --wp "$LOTUS_WP_URL" "${BRIEF[@]}" 2>&1 | redact || true
pause "undo the change"

step "6/6  One-click undo"
for (( i=${#CRS[@]}-1; i>=0; i-- )); do lotus rollback "${CRS[$i]}" --wp "$LOTUS_WP_URL" "${BRIEF[@]}"; done
note "Back to the original site (lunch promo $(live_price)). $TAB_NOTE"
note "Audit trail: PYTHONPATH=pipeline/orchestrator/src $PY -m lotus_pipeline audit ${CRS[0]}"
pause "show the golden-set scoreboard"

step "Golden-set regression (recorded model answers + fake WordPress: tests the deterministic layers, not a model)"
(cd "$ORCH" && PYTHONPATH="$ORCH/src" "$PY" -m lotus_pipeline.evals) | sed -n '/^Metrics/,$p'

step "Done. The site is still running at $LOTUS_WP_URL for questions; stop it with: $DEV down"
