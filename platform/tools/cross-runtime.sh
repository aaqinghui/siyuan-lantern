#!/bin/sh
# Only build isolated contexts. The caller decides whether to load them locally.
set -eu
: "${LANTERN_BUILD_TMP:?set an empty disposable build directory}"
: "${ZIG:?absolute path to the verified Zig 0.15.2 executable}"
case "$LANTERN_BUILD_TMP" in /tmp/lantern-*|/private/tmp/lantern-*) ;; *) exit 2 ;; esac
test "$("$ZIG" version)" = "0.15.2"
cmp "$(dirname "$ZIG")/LICENSE" verification/NOTICE-zig.txt
export ZIG_GLOBAL_CACHE_DIR="$LANTERN_BUILD_TMP/zig-cache" ZIG_LOCAL_CACHE_DIR="$LANTERN_BUILD_TMP/zig-cache/local"
for arch in arm64 amd64; do
  case "$arch" in arm64) cpu=aarch64 ;; amd64) cpu=x86_64 ;; esac
  out="$LANTERN_BUILD_TMP/$arch"
  mkdir -p "$out"
  test ! -e "$out/dist"
  export ZIG
  export ZCPU="$cpu" LANTERN_LINK_DIR="$out"
  CGO_ENABLED=1 GOOS=linux GOARCH="$arch" CC="python3 -B $PWD/tools/link_audit.py cc" \
    go build -a -buildvcs=false -trimpath -tags sqlite_fts5 -ldflags='-s -w -linkmode external' -o "$out/lantern" .
  python3 -B tools/link_audit.py finish "$arch" "$out/lantern"
  go run tools/notices.go linux "$arch" "$out/NOTICE-go.txt"
  python3 -B tools/runtime_image.py prepare "$arch" "$out"
  go version -m "$out/lantern"
done
