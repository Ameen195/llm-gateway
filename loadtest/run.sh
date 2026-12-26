#!/usr/bin/env bash
# Measures the gateway on this computer: 3 runs, each with a new gateway and an empty database.
#
#   bash loadtest/run.sh                 about 20 minutes, into loadtest/results
#   bash loadtest/run.sh --short FOLDER  about 2 minutes, only to see that it works
#
# It uses the throwaway gateway of the dashboard's tests: only the mock, no provider keys, and never
# your .env or your data. Needs Docker, and nothing else running that is busy.
set -euo pipefail
cd "$(dirname "$0")/.."

LOCUST=locustio/locust:2.48.0@sha256:9dd87640cce4fb863828f2a0c743edc8165ad5e13a1690f7ba2a71fc4c9e1081
PROJECT=llm-gateway-test
SCENARIOS="overhead tool limit-plain limit-budget nocache cache fallback"
here=$(pwd -W 2>/dev/null || pwd)
RUNS=3 SHORT=0 RESULTS=$here/loadtest/results
if [ "${1:-}" = --short ]; then RUNS=1 SHORT=1 RESULTS=$2; fi

cli() { docker compose --project-name "$PROJECT" exec -T api python -m app.cli "$@" 2>/dev/null; }

new_key() { # project
  local key
  key=$(cli create-key --project "$1" | tr -d '\r')
  cli set-rate-limit "${key:0:11}" 1000000 >/dev/null # Checked for every request, but never reached.
  echo "$key"
}

trap 'bash .github/scripts/test-gateway.sh down >/dev/null 2>&1' EXIT

for run in $(seq "$RUNS"); do
  echo "== Run $run"
  out=$RESULTS/run-$run
  mkdir -p "$out"
  bash .github/scripts/test-gateway.sh down >/dev/null 2>&1 || true
  bash .github/scripts/test-gateway.sh up >/dev/null

  keys=()
  for name in plain budget cache nocache fallback nofallback; do
    keys+=(--env "KEY_${name^^}=$(new_key "$name")")
  done
  for name in budget cache nocache; do cli set-budget --project "$name" 1000000 >/dev/null; done
  cli set-cache --project cache on >/dev/null
  cli set-fallback --project fallback mock/rate-limit mock/echo >/dev/null

  for scenario in $SCENARIOS; do
    echo "   $scenario"
    MSYS_NO_PATHCONV=1 docker run --rm --network "${PROJECT}_default" --volume "$here/loadtest:/loadtest:ro" \
      --volume "$out:/out" --user 0 --env OUT=/out --env "SCENARIO=$scenario" --env "SHORT=$SHORT" \
      "${keys[@]}" "$LOCUST" --locustfile /loadtest/locustfile.py --headless --only-summary \
      --host http://api:8000 --exit-code-on-error 0 --loglevel WARNING 2>&1 | grep -iE "error|warn|trace" || true
    test -s "$out/$scenario.csv.gz" || { echo "$scenario wrote nothing"; exit 1; }
  done

  sleep 3 # The last rows of the log are written in the background.
  docker compose --project-name "$PROJECT" exec -T postgres psql -U gateway -d gateway --csv --command "
    SELECT p.name AS project, coalesce(cache_status, '') AS cache, count(*) AS requests,
           sum(cost_usd) AS cost_usd, coalesce(sum(saved_usd), 0) AS saved_usd
    FROM request_logs JOIN projects p ON p.id = project_id
    WHERE p.name IN ('cache', 'nocache') GROUP BY 1, 2 ORDER BY 1, 2" | tr -d '\r' >"$out/costs.csv"
done
