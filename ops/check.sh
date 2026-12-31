#!/usr/bin/env bash
set -euo pipefail
export TZ=UTC PYTHONDONTWRITEBYTECODE=1 GOTOOLCHAIN=local

stage() {
  local label=$1 start=$SECONDS
  shift
  printf '\n==> %s\n' "$label"
  "$@" || { local rc=$?; printf 'FAILED: %s (%s)\n' "$label" "$rc" >&2; return "$rc"; }
  printf "DONE %s %ss\n" "$label" "$((SECONDS - start))"
}

stage source python3 -B ops/gate.py review
stage docs python3 -B platform/tools/verify-docs.py
(
  cd platform
  stage node-version test "$(node -v)" = v26.13.1
  stage go-version test "$(go env GOVERSION)" = go1.27.4
  stage go-download go mod download & modules=$!
  stage npm-install npm ci --prefer-offline --no-fund --no-audit --ignore-scripts
  wait "$modules"
  if [ "${RUNNER_OS:-}" = Linux ] && [ -n "${RUNNER_TEMP:-}" ]; then
    stage browsers python3 -I -B ../ops/browser.py prepare & browsers=$!
  fi
  stage go-modules go mod verify
  stage server npm run build:server & server=$!
  stage vet go vet ./... & vet=$!
  status=0
  stage frontend npm run check || status=$?
  wait "$server" || status=$?
  wait "$vet" || status=$?
  if [ "$status" != 0 ]; then exit "$status"; fi
  stage inventory node tools/audit.mjs --strict --scope=personal
  # Both isolated browser fixtures verify this digest after copying the server.
  LANTERN_TEST_PREBUILT_SHA256=$(python3 -c 'import hashlib; print(hashlib.sha256(open("lantern","rb").read()).hexdigest())')
  export LANTERN_TEST_PREBUILT_SHA256
  # Race fixtures have independent temp dirs. Both browser suites copy and
  # check the same binary. Only e2e writes screenshots. Reap every child.
  stage race go test -race -tags sqlite_fts5 -count=1 -timeout=5m ./... & race=$!
  status=0
  if [ -n "${browsers:-}" ]; then wait "$browsers" || status=$?; fi
  if [ "$status" = 0 ]; then
    if [ -n "${browsers:-}" ]; then
      stage browser-e2e python3 -I -B ../ops/browser.py browser-e2e & e2e=$!
      stage no-backup python3 -I -B ../ops/browser.py no-backup & backup=$!
    else
      stage browser-e2e npm run e2e & e2e=$!
      stage no-backup node tools/no-backup.mjs & backup=$!
    fi
    wait "$e2e" || status=$?
    wait "$backup" || status=$?
  fi
  wait "$race" || status=$?
  exit "$status"
)
stage delivery python3 -B ops/gate.py review-build
stage operations python3 -B -m unittest discover -s ops -p 'test_*.py'
