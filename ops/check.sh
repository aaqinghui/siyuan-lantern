#!/usr/bin/env bash
set -euo pipefail
export TZ=UTC PYTHONDONTWRITEBYTECODE=1 GOTOOLCHAIN=local
python3 -B ops/gate.py review
python3 -B platform/tools/verify-docs.py
(
  cd platform
  test "$(node -v)" = v26.13.1
  test "$(go env GOVERSION)" = go1.27.4
  go mod download
  npm ci --no-fund --no-audit --ignore-scripts
  npm run check
  npm run build:server
  go mod verify
  go vet ./...
  go test -race -tags sqlite_fts5 -count=1 -timeout=5m ./...
  node tools/audit.mjs --strict --scope=personal
  if [ "${RUNNER_OS:-}" = Linux ]; then
    ./node_modules/.bin/playwright install --with-deps chromium webkit
  fi
  npm run e2e
  node tools/no-backup.mjs
)
python3 -B ops/gate.py review-build
python3 -B -m unittest discover -s ops -p 'test_*.py'
