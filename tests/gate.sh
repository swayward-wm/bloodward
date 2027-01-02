#!/bin/sh
# Phase 1 Wayland gate; run inside nix develop with an ASan server binary.
set -eu
[ "$#" = 1 ] || { echo "usage: $0 ASAN_SERVER" >&2; exit 2; }
bw=$(realpath -e -- "$1")
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
server= client=
cleanup() {
    status=$?
    trap - EXIT
    if [ "$status" != 0 ]; then tail -n 50 "$tmp/server" "$tmp/client" 2>/dev/null || :; fi
    for pid in $client $server; do kill -KILL "$pid" 2>/dev/null || :; wait "$pid" 2>/dev/null || :; done
    rm -rf "$tmp"
    exit "$status"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
fail() { echo "gate: $*" >&2; exit 1; }
nm "$bw" 2>/dev/null | grep -Eq ' [TU] __asan_init$' || fail "not an ASan build: $bw"
await() {
    for _ in $(seq 250); do
        "$@" && return
        kill -0 "$server" 2>/dev/null || break
        sleep 0.02
    done
    fail "timed out waiting for $*"
}
fd_count() { set -- /proc/"$server"/fd/*; [ -L "$1" ] && echo "$#"; }
switches() { awk '/^voluntary_ctxt_switches:/ { print $2 }' /proc/"$server"/status; }
gone_count_is() { [ "$(grep -c '^ev kind=5 ' "$BW_LOG")" = "$1" ]; }
# Phase 1 sends a nonzero configure only after the toplevel's buffer commit.
mapped() {
    kill -0 "$client" 2>/dev/null && awk -v want="$1" '
        /xdg_toplevel#[0-9]+\.configure\([1-9][0-9]*, [1-9][0-9]*,/ {
            match($0, /xdg_toplevel#[0-9]+/); seen[substr($0, RSTART, RLENGTH)] = 1
        }
        END { exit(length(seen) != want) }
    ' "$tmp/client"
}
stop() { kill -"$1" "$2" && timeout 10 tail -s .05 --pid="$2" -f /dev/null; }
fixture=${XDG_TOPLEVEL_FIXTURE_SOURCE:-$HOME/hacking/swayward-wm/oracle/contrib/xdg-toplevel-fixture.c}
[ -r "$fixture" ] || fail "missing oracle fixture source: $fixture"
xml=$(pkg-config --variable=pkgdatadir wayland-protocols)/stable/xdg-shell/xdg-shell.xml
wayland-scanner client-header "$xml" "$tmp/xdg-shell-client-protocol.h"
ln -s xdg-shell-client-protocol.h "$tmp/xdg-shell.h"
wayland-scanner private-code "$xml" "$tmp/xdg-shell.c"
cc -Wall -Wextra -I"$tmp" tests/probe.c "$tmp/xdg-shell.c" -lwayland-client -o "$tmp/probe"
cc -Wall -Wextra -I"$tmp" "$fixture" "$tmp/xdg-shell.c" -lwayland-client -o "$tmp/fixture"
unset WAYLAND_SOCKET WAYLAND_DEBUG LSAN_OPTIONS
export XDG_RUNTIME_DIR="$tmp" WAYLAND_DISPLAY=wayland-1 WLR_BACKENDS=headless WLR_HEADLESS_OUTPUTS=3 BW_LOG="$tmp/server"
: > "$tmp/config"
BLOODWARD_TRACE=1 ASAN_OPTIONS=detect_leaks=1:halt_on_error=1 "$bw" -c "$tmp/config" >"$BW_LOG" 2>&1 & server=$!
await test -S "$tmp/wayland-1"
# Run shut-rd first so it cannot mistake a previous client's EV_CLIENT_GONE for its own.
for mode in shut-rd order malformed bad-request fullscreen; do
    timeout 10 "$tmp/probe" "$mode" >"$tmp/client" 2>&1 || fail "probe $mode failed"
done
out=$(timeout 10 "$tmp/probe" outputs) || fail 'probe outputs failed'
[ "$out" = "$(printf '%s\n' HEADLESS-3 HEADLESS-2 HEADLESS-1)" ] || fail "wrong output order: $out"
echo 'all six probes passed (including unconfigured_buffer then EOF)'
gone=6
await gone_count_is "$gone"
before=$(fd_count)
if command -v foot >/dev/null 2>&1; then
    WAYLAND_DEBUG=client foot -c /dev/null --app-id=fx sh -c 'sleep 9' >"$tmp/client" 2>&1 & client=$!
    await mapped 1
    stop TERM "$client"
    wait "$client" || :
    client= gone=7
    echo 'foot mapped'
else
    fail 'foot not installed'
fi
for i in $(seq 201); do
    WAYLAND_DEBUG=client "$tmp/fixture" app 0 0 0 0 1 >"$tmp/client" 2>&1 & client=$!
    await mapped 2
    [ "$i" != 1 ] || echo 'oracle fixture mapped both toplevels'
    if [ "$i" = 1 ]; then stop TERM "$client"; else kill -KILL "$client"; fi
    wait "$client" 2>/dev/null || :
    client=
done
await gone_count_is "$((gone + 201))"
sleep 0.1 # Let the last disconnect and any already armed one-shot frame timer drain.
after=$(fd_count)
[ "$before" = "$after" ] || fail "fd count changed: $before -> $after"
echo "200 SIGKILLs: server fd count unchanged ($before -> $after)"
before=$(switches)
sleep 3
after=$(switches)
[ -n "$before" ] && [ "$before" = "$after" ] || fail "idle voluntary switches: $before -> $after"
echo '3 idle seconds: no voluntary context switches'
stop TERM "$server"
code=0; wait "$server" || code=$?; server=
! grep -En 'AddressSanitizer|LeakSanitizer' "$BW_LOG" || fail 'sanitizer report'
[ "$code" = 0 ] && [ ! -e "$tmp/wayland-1" ] || fail "unclean SIGTERM shutdown (exit $code)"
echo 'SIGTERM: exit 0, socket removed, no ASan/LSan report'
if command -v Xwayland >/dev/null 2>&1; then
    ASAN_OPTIONS=detect_leaks=1:halt_on_error=1 python3 tests/xwayland.py "$bw"
fi
