#!/usr/bin/env bash
set -euo pipefail
export TZ=UTC PYTHONDONTWRITEBYTECODE=1 GOTOOLCHAIN=local

stage() {
  local label=$1
  shift
  printf '\n==> %s\n' "$label"
  "$@" || { local rc=$?; printf 'FAILED: %s (%s)\n' "$label" "$rc" >&2; return "$rc"; }
}

stage source python3 -B ops/gate.py review
stage docs python3 -B platform/tools/verify-docs.py
(
  cd platform
  stage node-version test "$(node -v)" = v26.13.1
  stage go-version test "$(go env GOVERSION)" = go1.27.4
  stage go-download go mod download & modules=$!
  stage npm-install npm ci --no-fund --no-audit --ignore-scripts
  wait "$modules"
  if [ "${RUNNER_OS:-}" = Linux ]; then
    stage browsers ./node_modules/.bin/playwright install --with-deps chromium webkit & browsers=$!
  fi
  stage go-modules go mod verify
  stage server npm run build:server & server=$!
  stage frontend npm run check
  wait "$server"
  stage inventory node tools/audit.mjs --strict --scope=personal
  stage vet go vet ./...
  stage race go test -race -tags sqlite_fts5 -count=1 -timeout=5m ./...
  if [ -n "${browsers:-}" ]; then wait "$browsers"; fi
  # Both isolated browser fixtures verify this digest after copying the server.
  LANTERN_TEST_PREBUILT_SHA256=$(python3 -c 'import hashlib; print(hashlib.sha256(open("lantern","rb").read()).hexdigest())')
  export LANTERN_TEST_PREBUILT_SHA256
  stage browser-e2e npm run e2e
  stage no-backup node tools/no-backup.mjs
)
stage delivery python3 -B ops/gate.py review-build
stage operations python3 -B -m unittest discover -s ops -p 'test_*.py'
