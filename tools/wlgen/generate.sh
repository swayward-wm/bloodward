#!/bin/sh
# Regenerates src/wl/gen.blood; `--check` fails on drift.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
out=$here/../../src/wl/gen.blood
new=$(mktemp)
trap 'rm -f "$new"' EXIT
# The core XML already includes wl_fixes.
(cd "$here" && blood run wlgen.main -- "$new" \
	"$(pkg-config --variable=pkgdatadir wayland-scanner)/wayland.xml" \
	"$(pkg-config --variable=pkgdatadir wayland-protocols)/stable/xdg-shell/xdg-shell.xml" \
	../../protocols/wlr-foreign-toplevel-management-unstable-v1.xml \
	../../protocols/cursor-shape-v1.xml \
	../../protocols/ext-data-control-v1.xml \
	../../protocols/ext-idle-notify-v1.xml \
	../../protocols/ext-session-lock-v1.xml \
	../../protocols/fractional-scale-v1.xml \
	../../protocols/idle-inhibit-unstable-v1.xml \
	../../protocols/keyboard-shortcuts-inhibit-unstable-v1.xml \
	../../protocols/linux-dmabuf-v1.xml \
	../../protocols/pointer-constraints-unstable-v1.xml \
	../../protocols/presentation-time.xml \
	../../protocols/primary-selection-unstable-v1.xml \
	../../protocols/relative-pointer-unstable-v1.xml \
	../../protocols/server-decoration.xml \
	../../protocols/single-pixel-buffer-v1.xml \
	../../protocols/tablet-v2.xml \
	../../protocols/viewporter.xml \
	../../protocols/wlr-data-control-unstable-v1.xml \
	../../protocols/wlr-gamma-control-unstable-v1.xml \
	../../protocols/wlr-layer-shell-unstable-v1.xml \
	../../protocols/wlr-output-management-unstable-v1.xml \
	../../protocols/wlr-output-power-management-unstable-v1.xml \
	../../protocols/wlr-screencopy-unstable-v1.xml \
	../../protocols/xdg-activation-v1.xml \
	../../protocols/xdg-decoration-unstable-v1.xml \
	../../protocols/xdg-output-unstable-v1.xml \
	"$(pkg-config --variable=pkgdatadir wayland-protocols)/staging/xwayland-shell/xwayland-shell-v1.xml" \
	../../protocols/ext-foreign-toplevel-list-v1.xml \
	../../protocols/ext-image-capture-source-v1.xml \
	../../protocols/ext-image-copy-capture-v1.xml \
	../../protocols/xdg-foreign-unstable-v2.xml \
	../../protocols/tearing-control-v1.xml \
	../../protocols/alpha-modifier-v1.xml \
	../../protocols/xdg-toplevel-tag-v1.xml)
if [ "${1-}" = --check ]; then cmp "$new" "$out"; else cp "$new" "$out"; fi
