#!/usr/bin/env bash
# Makes a key for evaluations in the gateway of this CI job, for the steps that follow. The gateway
# and its database disappear with the job, so the key is worth nothing afterwards.
set -euo pipefail

key=$(docker compose exec -T api python -m app.cli create-key --project ci --evals)
echo "::add-mask::$key"
echo "GATEWAY_API_KEY=$key" >> "$GITHUB_ENV"
docker compose exec -T api python -m app.cli set-rate-limit "${key:0:11}" 6000
