#!/usr/bin/env bash
# The size, line count, memory and idle gates of PLAN §5.3, on a headless session. Run inside
# nix develop, with swaymsg in PATH. The DRM rows need a TTY, and someone to watch it.
set -u
cd "$(dirname "$0")/.."
bad=0 tmp=$(mktemp -d) pid= tracer=
trap '[ -z "$pid" ] || kill -KILL "$pid" 2>/dev/null; rm -rf "$tmp"' EXIT
say() { printf '%-44s %12s   %s\n' "$1" "$2" "$3"; }
# at_most NAME VALUE LIMIT UNIT
at_most() {
    if [ "$2" -le "$3" ]; then say "$1" "$2 $4" "pass (<= $3)"; else say "$1" "$2 $4" "FAIL (<= $3)"; bad=1; fi
}
die() { echo "verify-gates: $*" >&2; [ ! -f "$tmp/log" ] || tail -n 20 "$tmp/log" >&2; exit 1; }
count() { git ls-files -- "$@" | while read -r f; do [ ! -f "$f" ] || cat "$f"; done | wc -l; }

at_most 'hand-written lines' "$(count '*.blood' '*.c' '*.h' '*.sh' ':!src/wl/gen.blood' ':!packaging/**')" 38000 lines
at_most 'src/ffi/shim.c' "$(wc -l < src/ffi/shim.c)" 400 lines

mkdir -p build
for opt in 3 s; do
    blood build bloodward.main --release --opt "$opt" --lto thin -o "build/bloodward-o$opt" >"$tmp/build" 2>&1 || { cat "$tmp/build"; die "cannot build --opt $opt"; }
    strip -o "$tmp/stripped" "build/bloodward-o$opt"
    at_most "stripped size, --opt $opt" "$(stat -c %s "$tmp/stripped")" $(($([ "$opt" = 3 ] && echo 4 || echo 3) * 1048576)) bytes
done
bw=$PWD/build/bloodward-o3

fixture=${XDG_TOPLEVEL_FIXTURE_SOURCE:-$HOME/hacking/swayward-wm/oracle/contrib/xdg-toplevel-fixture.c}
[ -r "$fixture" ] || die "missing oracle fixture source: $fixture"
command -v swaymsg >/dev/null || die 'swaymsg is not in PATH'
xml=$(pkg-config --variable=pkgdatadir wayland-protocols)/stable/xdg-shell/xdg-shell.xml
wayland-scanner client-header "$xml" "$tmp/xdg-shell-client-protocol.h"
wayland-scanner private-code "$xml" "$tmp/xdg-shell.c"
cc -I"$tmp" "$fixture" "$tmp/xdg-shell.c" -lwayland-client -o "$tmp/fixture" || die 'cannot build the fixture client'

unset WAYLAND_DISPLAY WAYLAND_SOCKET DISPLAY
export XDG_RUNTIME_DIR=$tmp SWAYSOCK=$tmp/ipc WLR_BACKENDS=headless
: > "$tmp/config"
await() { for _ in $(seq 200); do "$@" && return; sleep 0.05; done; die "timed out waiting for: $*"; }
windows() { swaymsg -s "$SWAYSOCK" -r -t get_tree | grep -o '"app_id": *"' | wc -l; }
windows_are() { [ "$(windows)" = "$1" ]; }
dirty() { awk '/^Private_Dirty:/ { print $2 }' "/proc/$pid/smaps_rollup"; }
rss() { awk '/^VmRSS:/ { print $2 }' "/proc/$pid/status"; }
memory() { at_most "$1: Private_Dirty" "$(dirty)" "$2" KiB; at_most "$1: VmRSS" "$(rss)" "$3" KiB; }
# Each client opens two windows.
open_clients() { for _ in $(seq "$1"); do WAYLAND_DISPLAY=wayland-1 "$tmp/fixture" app 0 0 0 0 1 >/dev/null 2>&1 & clients="$clients $!"; done; }
close_clients() { kill $clients; wait $clients 2>/dev/null; clients=; await windows_are 0; }

"$bw" -c "$tmp/config" >"$tmp/log" 2>&1 & pid=$!
await test -S "$SWAYSOCK"; sleep 1
memory 'headless, idle' 6144 28672
clients=
open_clients 25; await windows_are 50
for _ in $(seq 100); do swaymsg -s "$SWAYSOCK" -r -t get_tree >/dev/null; done
sleep 1
memory '50 windows and 100 queries' 12288 35840
close_clients
# The first rounds only fill the allocator's free lists.
for _ in 1 2 3 4; do open_clients 25; await windows_are 50; close_clients; done
sleep 1; d0=$(dirty) r0=$(rss)
for _ in 1 2 3 4; do open_clients 25; await windows_are 50; close_clients; done
sleep 1; d1=$(dirty) r1=$(rss)
at_most 'after 200 more windows: Private_Dirty drift' $(((d1 - d0) * 1000 / d0)) 10 permille
at_most 'after 200 more windows: VmRSS drift' $(((r1 - r0) * 1000 / r0)) 10 permille
kill -TERM "$pid"; wait "$pid" || die "the compositor exited $? on SIGTERM"; pid=

# One poll call has to start before the window and still block when that ends.
strace -f -ttt -T -o "$tmp/trace" -e trace=epoll_wait,epoll_pwait,epoll_pwait2,ppoll,poll "$bw" -c "$tmp/config" >"$tmp/log" 2>&1 & tracer=$!
await test -S "$SWAYSOCK"
pid=$(pgrep -o -P "$tracer") || die 'the compositor exited at startup'
ticks() { awk '{ print $14 + $15 }' "/proc/$pid/stat"; }
sleep 3; c0=$(ticks) t0=$(date +%s.%N); sleep 10; t1=$(date +%s.%N) c1=$(ticks)
[ -n "$c1" ] || die 'the compositor died while idle'
kill -TERM "$pid"; wait "$tracer" || die 'the compositor did not end cleanly'; p=$pid pid=
polls=$(awk -v p="$p" -v a="$t0" -v b="$t1" '
    $1 == p && / resumed>/ { if (start && !end) end = $2; next }
    $3 ~ /^(epoll_|p?poll)/ {
        if ($2 > a && $2 < b) n++
        if ($1 == p && $2 <= a) { start = $2; end = $NF ~ /^<[0-9.]+>$/ ? $2 + substr($NF, 2) : 0 }
    }
    END { print start && end >= b ? n + 0 : 99999 }' "$tmp/trace")
at_most 'poll calls started in 10 idle seconds' "$polls" 0 calls
at_most 'CPU ticks in 10 idle seconds' "$((c1 - c0))" 0 ticks
exit "$bad"
