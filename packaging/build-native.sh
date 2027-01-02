#!/usr/bin/env bash
# Run with only Blood + its LLVM from Nix; link with the distro's compiler/libs.
set -euo pipefail
cc=$(mktemp)
trap 'rm -f "$cc"' EXIT
drm_include=$(pkg-config --variable=includedir libdrm)
printf '#!/bin/sh\nexec clang -isystem "%s/libdrm" "$@"\n' "$drm_include" >"$cc"
chmod +x "$cc"
export BLOOD_CPU=generic BLOOD_CC="$cc" BLOOD_RELEASE_CC="$cc"
blood --version | grep '^blood 0.0.30 '
lock=$(sha256sum package.lock)
blood pkg fetch
sha256sum --check --status <<<"$lock"
mkdir -p build
blood build bloodward.main --offline --release --opt 3 --lto off -o build/bloodward
elf=$(readelf -ldW build/bloodward)
if grep '/nix/store' <<<"$elf"; then
  echo 'Native binary unexpectedly references the Nix store' >&2; exit 1
fi
