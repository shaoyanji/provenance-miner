#!/usr/bin/env bash
# End-to-end smoke test against the running docker compose stack, using only curl:
# create a tenant, submit a mine run, wait for the worker, fetch the markdown report.
set -euo pipefail

API="${PM_API_URL:-http://localhost:${API_PORT:-8000}}"
COMPOSE="${COMPOSE:-docker compose}"

fail() { echo "FAIL: $*" >&2; exit 1; }
field() { python3 -c "import json,sys; print(json.load(sys.stdin)$1)"; }

curl -fsS "$API/readyz" >/dev/null || fail "$API/readyz is not ready"

KEY="$($COMPOSE exec -T api pm-admin create-tenant --name "smoke-$(date +%s)-$RANDOM" --quiet)"
[[ "$KEY" == pm_live_* ]] || fail "could not create an API key"
AUTH="Authorization: Bearer $KEY"

ACCEPTED="$(curl -fsS -X POST "$API/v1/mine" -H "$AUTH" -H 'Content-Type: application/json' -d '{
  "query": "solid state battery",
  "candidates": [
    {"claim": "QuantumScape shipped B-sample solid state battery cells to automakers in 2024.",
     "url": "https://www.reuters.com/technology/quantumscape-b-sample", "publisher": "Reuters",
     "excerpt": "QuantumScape shipped B-sample solid state battery cells to automakers."},
    {"claim": "Toyota plans to launch solid state battery vehicles by 2027.",
     "url": "https://www.ft.com/content/toyota-solid-state",
     "excerpt": "Toyota plans to launch solid state battery vehicles by 2027."},
    {"claim": "QuantumScape shipped B-sample solid state battery cells to automakers in 2024.",
     "url": "https://www.reuters.com/technology/quantumscape-b-sample"}
  ]}')"
RUN_ID="$(field '["id"]' <<<"$ACCEPTED")"
echo "queued run $RUN_ID"

STATUS=queued
for _ in $(seq 1 120); do
  STATUS="$(curl -fsS "$API/v1/runs/$RUN_ID" -H "$AUTH" | field '["status"]')"
  [[ "$STATUS" == queued || "$STATUS" == running ]] || break
  sleep 0.5
done
[[ "$STATUS" == succeeded ]] || fail "run ended as '$STATUS'"

REPORT="$(curl -fsS "$API/v1/runs/$RUN_ID/report?format=md" -H "$AUTH")"
grep -q '^# Evidence report: solid state battery' <<<"$REPORT" || fail "not an evidence report"
grep -q '^## Rejection log' <<<"$REPORT" || fail "report has no rejection log"
grep -q '`duplicate`' <<<"$REPORT" || fail "rejection log is missing the duplicate"

echo "$REPORT"
echo
echo "OK: run $RUN_ID succeeded and the report has a rejection log"
