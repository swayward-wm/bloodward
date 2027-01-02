#!/bin/sh
# run-client.sh CMD...: runs CMD against a fresh bloodward; passes when both exit 0.
# `./probe MODE` compiles tests/probe.c first. BW names a server binary to use as is.
set -eu
cd "$(dirname "$0")/.."
[ -n "${BW-}" ] || { mkdir -p build && BW=build/bw && blood build bloodward.main -o "$BW"; }
tmp=$(mktemp -d)
server=
trap '[ -z "$server" ] || { kill "$server" 2>/dev/null || :; wait "$server" || :; }; rm -rf "$tmp"' EXIT
if [ "$1" = ./probe ]; then
	xml=$(pkg-config --variable=pkgdatadir wayland-protocols)/stable/xdg-shell/xdg-shell.xml
	wayland-scanner client-header "$xml" "$tmp/xdg-shell.h"
	wayland-scanner private-code "$xml" "$tmp/xdg-shell.c"
	cc -Wall -Wextra -I"$tmp" tests/probe.c "$tmp/xdg-shell.c" -lwayland-client -o "$tmp/probe"
	shift && set -- "$tmp/probe" "$@"
fi
export XDG_RUNTIME_DIR="$tmp" WAYLAND_DISPLAY=wayland-1 BW_LOG="$tmp/log" BLOODWARD_TRACE=1
export WLR_BACKENDS="${WLR_BACKENDS:-headless}"
timeout -k 5 0 "$BW" 2>"$BW_LOG" & server=$!
for _ in $(seq 100); do [ ! -S "$tmp/wayland-1" ] && kill -0 "$server" 2>/dev/null || break; sleep 0.05; done
[ -S "$tmp/wayland-1" ] || { cat "$BW_LOG"; echo "server exited or timed out before its socket appeared"; exit 1; }
client=0 code=0
timeout 20 "$@" || client=$?
kill "$server" || client=1 # it must still be running
wait "$server" || code=$?
server=
cat "$BW_LOG"
echo "client exit $client, server exit $code"
[ "$client$code" = 00 ] && [ ! -e "$tmp/wayland-1" ]
