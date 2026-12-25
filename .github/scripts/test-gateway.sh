#!/usr/bin/env bash
# A throwaway gateway for tests of the dashboard, next to the one you may be using.
#
#   test-gateway.sh up     starts it on port 8100, with an admin password that is only for tests
#   test-gateway.sh down   stops it and deletes its database
#
# It has a project name, ports and an env file of its own, so it never reads your .env or touches
# your data. It has no provider keys: only the mock works.
set -euo pipefail
cd "$(dirname "$0")/../.."

export COMPOSE_PROJECT_NAME=llm-gateway-test
PASSWORD="throwaway password for tests"
API=http://127.0.0.1:8100
env_file=$(mktemp)
trap 'rm -f "$env_file"' EXIT
printf 'API_PORT=8100\nPOSTGRES_PORT=55433\nREDIS_PORT=56380\n' > "$env_file"
# What is set in the shell would win over the file.
unset GEMINI_API_KEY GROQ_API_KEY ADMIN_PASSWORD_HASH API_PORT POSTGRES_PORT REDIS_PORT
compose() { docker compose --env-file "$env_file" "$@"; }

log_in() { # prints the status
  curl --silent --output /dev/null --write-out '%{http_code}' "$API/admin/login" \
    --header 'Content-Type: application/json' --header 'Sec-Fetch-Site: same-origin' \
    --data "{\"password\": \"$1\"}"
}

expect() { # what, wanted, got
  if [ "$2" != "$3" ]; then echo "FAILED: $1: expected $2, got $3"; compose logs api | tail -20; exit 1; fi
  echo "ok: $1"
}

if [ "${1:-}" = down ]; then
  compose down --volumes
  exit 0
fi

compose build --quiet
# The same line that `python -m app.cli hash-password` prints.
line=$(compose run --rm --no-deps -T api python -c \
  "import sys; from app.core.passwords import env_line, hash_password; print(env_line(hash_password(sys.argv[1])))" \
  "$PASSWORD")

# Without its quotes, Compose replaces the parts after the $ signs, and nobody can log in.
echo "$line" | tr -d "'" >> "$env_file"
compose up --detach --wait --wait-timeout 120 2>&1 | tail -1
expect "a line without quotes does not work" 503 "$(log_in "$PASSWORD")"

# With them, every character arrives.
sed -i '/ADMIN_PASSWORD_HASH/d' "$env_file"
echo "$line" >> "$env_file"
compose up --detach --wait --wait-timeout 120 2>&1 | tail -1
arrived=$(compose exec -T api printenv ADMIN_PASSWORD_HASH)
expect "the hash arrives unchanged" "$line" "ADMIN_PASSWORD_HASH='$arrived'"
expect "the password works" 200 "$(log_in "$PASSWORD")"
expect "another password does not" 401 "$(log_in "not the password")"
compose exec -T api python -m app.cli reset-login-limit
echo "Ready: $API"
