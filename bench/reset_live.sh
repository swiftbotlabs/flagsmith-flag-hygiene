#!/bin/bash
# Put the live demo project back to its demo state before a benchmark run:
# standard flags re-seeded (states restored, unarchived, re-created if missing), a running experiment per A/B flag
# (a new one when the last was completed), simulated traffic for new experiments, and fresh results.
# Needs the Flagsmith CLI authenticated (FLAGSMITH_API_KEY + FLAGSMITH_PROJECT) and FLAGSMITH_SERVER_KEY for traffic.
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PY:-python3}
python3 -u tests/seed_live.py | tail -1
out=$(python3 -u tests/seed_experiment.py)
echo "$out"
tag=$(date -u +%H%M%S)
if echo "$out" | grep -q "checkout_cta: feature"; then
  $PY -u tests/simulate_traffic.py --flag checkout_cta --event checkout_click --rate control=0.10 --rate buy_now=0.16 --users 1200 --prefix cta-$tag --seed 31
fi
if echo "$out" | grep -q "search_placeholder: feature"; then
  $PY -u tests/simulate_traffic.py --flag search_placeholder --event search_submitted --rate control=0.20 --rate examples=0.20 --users 1200 --prefix sp-$tag --seed 32
fi
K=$(flagsmith environment list --jq '[.[]|select(.name=="Production")][0].api_key')
for x in $(flagsmith api "api/v1/environments/$K/experiments/" --jq '[.results[]|select(.status=="running")|.id]|.[]'); do
  flagsmith api "api/v1/environments/$K/experiments/$x/results/refresh/" -X POST >/dev/null 2>&1 || true
  for i in $(seq 1 30); do
    r=$(flagsmith api "api/v1/environments/$K/experiments/$x/results/" --jq '(.results.payload.metrics // [])[0].inference // {} | map_values(.chance_to_win*1000|floor/10)' 2>/dev/null || true)
    [ -n "$r" ] && [ "$r" != "{}" ] && break
    sleep 5
  done
  echo "experiment $x: $r"
done
