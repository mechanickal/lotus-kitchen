#!/usr/bin/env bash
# Runs the lotus-pipeline test suite against a real local WordPress.
#
#   pipeline/wordpress/tests/run.sh
#
# Sets up (or reuses) the environment from ../dev-env.sh; honours LOTUS_WP_DIR and PORT.
# Exits non-zero on any failure.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WP_ROOT="$(dirname "$HERE")"
DEV_ENV="$WP_ROOT/dev-env.sh"
PORT="${PORT:-8881}"
UNCONFIGURED_PORT=$((PORT + 1))

step() { printf '\n== %s\n' "$*"; }

step "php -l"
find "$WP_ROOT" -name '*.php' -print0 | xargs -0 -n1 php -l >/dev/null
echo "all PHP files parse"

step "catalog parity (PHP rules vs settings-catalog.json)"
php "$HERE/catalog_parity_test.php"

step "WordPress"
"$DEV_ENV" up
eval "$("$DEV_ENV" env)"
log_lines_before=$( (wc -l <"$LOTUS_WP_DIR/debug.log") 2>/dev/null || echo 0)

step "second server without the secret constants (503 lotus_not_configured)"
LOTUS_DEV_UNCONFIGURED=1 php -S "127.0.0.1:$UNCONFIGURED_PORT" -t "$LOTUS_WP_SITE" "$WP_ROOT/dev/router.php" \
  >"$LOTUS_WP_DIR/server-unconfigured.log" 2>&1 &
unconfigured_pid=$!
trap 'kill "$unconfigured_pid" 2>/dev/null || true' EXIT
for _ in $(seq 1 50); do
  curl -fsS -o /dev/null "http://127.0.0.1:$UNCONFIGURED_PORT/?rest_route=/" 2>/dev/null && break
  sleep 0.2
done
export LOTUS_WP_URL_UNCONFIGURED="http://127.0.0.1:$UNCONFIGURED_PORT"
echo "listening on $LOTUS_WP_URL_UNCONFIGURED"

step "integration tests"
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover --start-directory "$HERE" --pattern 'test_*.py' --verbose

step "PHP notices from the plugin"
# PHP 8.5+ appends a stack trace to fatal errors. The deliberate fatal from dev/test-hooks.php passes through
# plugin frames, so match only the log entries themselves, not the "#N ..." frame lines under them.
if [[ -f "$LOTUS_WP_DIR/debug.log" ]] && tail -n "+$((log_lines_before + 1))" "$LOTUS_WP_DIR/debug.log" \
  | grep -v -E '^(#[0-9]+ |Stack trace:)' | grep -F "lotus-pipeline"; then
  echo "the plugin logged PHP warnings or notices (above)" >&2
  exit 1
fi
echo "none"
