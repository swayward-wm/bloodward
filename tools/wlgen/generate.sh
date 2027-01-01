#!/bin/sh
# Regenerates src/wl/gen.blood; `--check` fails on drift.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
out=$here/../../src/wl/gen.blood
new=$(mktemp)
trap 'rm -f "$new"' EXIT
(cd "$here" && blood run wlgen.main -- "$new" \
	"$(pkg-config --variable=pkgdatadir wayland-scanner)/wayland.xml" \
	"$(pkg-config --variable=pkgdatadir wayland-protocols)/stable/xdg-shell/xdg-shell.xml" \
	../../protocols/wlr-foreign-toplevel-management-unstable-v1.xml)
if [ "${1-}" = --check ]; then cmp "$new" "$out"; else cp "$new" "$out"; fi
