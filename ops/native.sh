#!/usr/bin/env bash
# Hosted disposable Linux runners only. This script never logs into a registry.
set -Eeuo pipefail
stage=host
trap 'printf "FAILED: native %s (line %s)\\n" "$stage" "$LINENO" >&2' ERR
test "${GITHUB_ACTIONS:-}" = true
test "${RUNNER_ENVIRONMENT:-}" = github-hosted
case "$(uname -m)" in
  x86_64) arch=amd64; cpu=x86_64; checksum=02aa270f183da276e5b5920b1dac44a63f1a49e55050ebde3aecc9eb82f93239 ;;
  aarch64) arch=arm64; cpu=aarch64; checksum=958ed7d1e00d0ea76590d27666efbf7a932281b3d7ba0c6b01b0ff26498f667f ;;
  *) exit 1 ;;
esac
test "$1" = "$arch"
root=$(mktemp -d "${RUNNER_TEMP:?}/lantern.XXXXXXXX")
cd platform
stage=dependencies
test "$(node -v)" = v26.13.1
test "$(go env GOVERSION)" = go1.27.4
zig="$root/zig-$cpu-linux-0.15.2/zig"
(
  stage=zig
  archive="$RUNNER_TEMP/zig-archive"
  if ! printf '%s  %s\n' "$checksum" "$archive" | sha256sum -c --status - 2>/dev/null; then
    curl -fsSL --proto '=https' --proto-redir '=https' --connect-timeout 20 --retry 2 --retry-max-time 90 --max-time 480 "https://ziglang.org/download/0.15.2/zig-$cpu-linux-0.15.2.tar.xz" -o "$root/zig.tar.xz"
    printf '%s  %s\n' "$checksum" "$root/zig.tar.xz" | sha256sum -c -
    mv -f "$root/zig.tar.xz" "$archive"
  fi
  tar -xf "$archive" -C "$root"
  test "$("$zig" version)" = 0.15.2
  cmp "$(dirname "$zig")/LICENSE" verification/NOTICE-zig.txt
) & toolchain=$!
(go mod download && go mod verify) & modules=$!
if [ "${2:-}" = warm ]; then
  test "$GITHUB_EVENT_NAME" = workflow_dispatch
  test "$GITHUB_REF" = refs/heads/main
  wait "$modules"
  wait "$toolchain"
  exit 0
fi
if [ "${2:-}" = release ]; then
  # Different output directory from the service. Never seal until both finish.
  (GOBIN="$RUNNER_TEMP/tools" GOSUMDB=sum.golang.org go install filippo.io/age/cmd/age@v1.2.1) & age_build=$!
fi
npm ci --prefer-offline --no-fund --no-audit --ignore-scripts
stage=assets
# Review images contain only admin assets. The common job owns the tested ZIP.
# Protected native jobs still independently derive and check both ZIP hashes.
if [ "${2:-}" = release ]; then
  npm run build & assets=$!
else
  ./node_modules/.bin/vite build & assets=$!
fi
stage=go-modules
wait "$modules"
stage=zig
wait "$toolchain"
stage=link
out="$root/context"
mkdir "$out"
export ZIG="$zig" ZCPU="$cpu" LANTERN_LINK_DIR="$out"
CGO_ENABLED=1 GOOS=linux GOARCH="$arch" CC="python3 -B $PWD/tools/link_audit.py cc" \
  go build -a -buildvcs=false -trimpath -tags sqlite_fts5 -ldflags='-s -w -linkmode external' -o "$out/lantern" .
python3 -B tools/link_audit.py finish "$arch" "$out/lantern"
go run tools/notices.go linux "$arch" "$out/NOTICE-go.txt"
# Check the service actually linked for this image, without a second Go build.
cp "$out/lantern" lantern
cp "$out/NOTICE-go.txt" artifacts/NOTICE-go.txt
stage=assets
wait "$assets"
stage=image
python3 -B tools/runtime_image.py prepare "$arch" "$out"
docker build --network=none --provenance=false --platform "linux/$arch" -t "lantern:ready-$arch" "$out"
docker image save "lantern:ready-$arch" > "artifacts/lantern-$arch.tar"
if [ "${2:-}" = release ]; then
  # The image gate includes runtime_image.py verify and checks service rights.
  (cd .. && python3 -B ops/gate.py store && python3 -B ops/gate.py "image-$arch")
else
  python3 -B tools/runtime_image.py verify "$arch" "artifacts/lantern-$arch.tar"
fi
verified_sha="$(sha256sum "artifacts/lantern-$arch.tar" | cut -d ' ' -f1)"
stage=original-smoke
sudo -n env LANTERN_SHORT_GUEST=isolated python3 -I -B ../ops/smoke_original.py "$arch"
stage=metrics
if ! sudo -n env LANTERN_SHORT_GUEST=isolated LANTERN_EVIDENCE_DIR="$root/evidence" python3 -I -B ../ops/measure.py "$arch" candidate > "$root/metrics.json"; then
  # Emit only the redacted report. Docker output, HTTP bodies and fixture volumes stay private.
  python3 -I -B ../ops/measure_evidence.py "$root/metrics.json"
  echo "FAILED: native metrics" >&2
  exit 1
fi
python3 -I -B ../ops/check_metrics.py "$arch" "$root/metrics.json"
test "$(sha256sum "artifacts/lantern-$arch.tar" | cut -d ' ' -f1)" = "$verified_sha"
stage=export
tested_id="$(python3 -I -B -c 'import json,sys; print(json.load(open(sys.argv[1]))["image"])' "$root/metrics.json")"
printf '%s\n%s\n' "$verified_sha" "$tested_id" > "artifacts/tested-$arch.sha256"
(cd .. && python3 -I -B ops/push_image.py check-export "$arch")
if [ "${2:-}" = release ]; then
  stage=age
  wait "$age_build"
fi
