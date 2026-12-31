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
  # Independent Go fixtures only use temporary roots. Never wait for vet
  # before starting race, and never let their exit statuses disappear.
  stage race go test -race -tags sqlite_fts5 -count=1 -timeout=5m ./... & race=$!
  stage vet go vet ./... & vet=$!
  stage server npm run build:server & server=$!
  status=0
  stage frontend npm run check || status=$?
  wait "$server" || status=$?
  if [ "$status" = 0 ]; then
    stage inventory node tools/audit.mjs --strict --scope=personal || status=$?
  fi
  if [ "$status" = 0 ]; then
    # Only tool preparation overlaps load. The operations suite checks
    # continuous clock coverage and runs once after the parallel workers exit.
    if [ "${GITHUB_ACTIONS:-}" = true ] && [ "${RUNNER_OS:-}" = Linux ]; then
      if ! command -v age >/dev/null || ! command -v age-keygen >/dev/null; then
        (
          cd ..
          export GOBIN="$RUNNER_TEMP/age-tools" GOSUMDB=sum.golang.org
          stage age go install filippo.io/age/cmd/{age,age-keygen}@v1.2.1
        ) & age_build=$!
      fi
    fi
    LANTERN_TEST_PREBUILT_SHA256=$(python3 -c 'import hashlib; print(hashlib.sha256(open("lantern","rb").read()).hexdigest())')
    export LANTERN_TEST_PREBUILT_SHA256
  fi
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
  if [ -n "${age_build:-}" ]; then
    wait "$age_build" || status=$?
    export PATH="$RUNNER_TEMP/age-tools:$PATH"
  fi
  wait "$vet" || status=$?
  wait "$race" || status=$?
  if [ "$status" != 0 ]; then exit "$status"; fi
  cd ..
  if [ "${GITHUB_ACTIONS:-}" = true ] && [ "${RUNNER_OS:-}" = Linux ]; then
    command -v age >/dev/null && command -v age-keygen >/dev/null || exit 1
  fi
  stage operations python3 -B -m unittest discover -s ops -p 'test_*.py'
)
stage delivery python3 -B ops/gate.py review-build
