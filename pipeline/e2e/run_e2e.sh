#!/usr/bin/env bash
# End-to-end run of the Lotus pipeline against a real local WordPress + lotus/v1 mu-plugin.
#
#   pipeline/e2e/run_e2e.sh              # PASS/FAIL per step; non-zero exit on any failure
#   pipeline/e2e/run_e2e.sh --evidence   # also writes screenshots + console log to docs/ai-agency/evidence/
#
# Uses pipeline/wordpress/dev-env.sh (honours LOTUS_WP_DIR and PORT, like tests/run.sh). A server
# this script starts is stopped again on exit; one that was already running is left running.
# Needs PHP 8.0+ with pdo_sqlite, git and Python 3.11+; --evidence also needs Node with Playwright.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$HERE/../.." && pwd)"
DEV_ENV="$REPO_ROOT/pipeline/wordpress/dev-env.sh"
EVIDENCE_DIR="$REPO_ROOT/docs/ai-agency/evidence"

evidence=false
case "${1:-}" in
  "") ;;
  --evidence) evidence=true ;;
  *) echo "usage: $0 [--evidence]" >&2; exit 2 ;;
esac

started_here=false
if ! "$DEV_ENV" env >/dev/null 2>&1 || ! curl -fsS -o /dev/null "http://127.0.0.1:${PORT:-8881}/" 2>/dev/null; then
  started_here=true
fi
"$DEV_ENV" up
if $started_here; then
  trap '"$DEV_ENV" down' EXIT
fi
eval "$("$DEV_ENV" env)"

export PYTHONPATH="$REPO_ROOT/pipeline/orchestrator/src${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONDONTWRITEBYTECODE=1
driver=(python3 "$HERE/e2e.py")

if $evidence; then
  mkdir -p "$EVIDENCE_DIR"
  # The driver never prints secrets or preview tokens; the log is safe to commit.
  "${driver[@]}" --evidence "$EVIDENCE_DIR" 2>&1 | tee "$EVIDENCE_DIR/e2e-output.txt"
  exit "${PIPESTATUS[0]}"
fi
"${driver[@]}"
