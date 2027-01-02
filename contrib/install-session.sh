#!/usr/bin/env bash
# Install an existing Bloodward build for your login manager; no config is changed.
set -euo pipefail
repo=$(dirname -- "$(readlink -f -- "$0")")/..

usage() { printf 'Usage: %s [--prefix DIR] [BLOODWARD_BINARY | --uninstall]\n' "$0"; }
bad_usage() { usage >&2; exit 2; }
prefix= source_bin= uninstall=0
while [ "$#" -gt 0 ]; do
    case $1 in
        --help|-h) [ "$#" -eq 1 ] && [ "$uninstall" -eq 0 ] && [ -z "$source_bin" ] || bad_usage; usage; exit ;;
        --prefix) [ "$#" -ge 2 ] || bad_usage; prefix=$2; shift; [[ $prefix = /* ]] || bad_usage ;;
        --prefix=*) prefix=${1#*=}; [[ $prefix = /* ]] || bad_usage ;;
        --uninstall) [ "$uninstall" -eq 0 ] && [ -z "$source_bin" ] || bad_usage; uninstall=1 ;;
        -*) bad_usage ;;
        *) [ "$uninstall" -eq 0 ] && [ -z "$source_bin" ] || bad_usage; source_bin=$1 ;;
    esac
    shift
done

dest=${DESTDIR:-}
if [ -n "$prefix" ]; then
    bin=${prefix%/}/bin
    units=${prefix%/}/lib/systemd/user
    portals=${prefix%/}/share/xdg-desktop-portal
    entry=${prefix%/}/share/wayland-sessions/bloodward.desktop
else
    bin=$HOME/.local/bin
    units=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
    portals=${XDG_CONFIG_HOME:-$HOME/.config}/xdg-desktop-portal
    entry=${XDG_DATA_HOME:-$HOME/.local/share}/bloodward/bloodward.desktop
fi
sessions=${BLOODWARD_SESSION_DIR:-/usr/local/share/wayland-sessions}
# An explicitly supplied prefix, even /, uses the system layout.
if [ "$uninstall" -eq 1 ]; then
    rm -f -- "$dest$bin/bloodward" "$dest$bin/bloodwardmsg" "$dest$bin/bloodward-session" \
        "$dest$units/bloodward.service" "$dest$units/bloodward-shutdown.target" \
        "$dest$portals/bloodward-portals.conf" "$dest$entry"
    if [ -z "$prefix" ] && [ -z "$dest" ]; then
        printf 'Remove the login manager entry separately: sudo rm -f -- %q\n' "$sessions/bloodward.desktop"
    fi
    exit
fi
source_bin=${source_bin:-$repo/build/bloodward}
[ -x "$source_bin" ] || { echo "No executable at $source_bin; build Bloodward first." >&2; exit 1; }
mkdir -p -- "$dest$bin" "$dest$units" "$dest$portals" "$(dirname -- "$dest$entry")"
install -m755 -- "$source_bin" "$dest$bin/bloodward"
ln -sfn -- bloodward "$dest$bin/bloodwardmsg"
install -m755 -- "$repo"/resources/bloodward-session "$dest$bin/bloodward-session"
install -m644 -- "$repo"/resources/bloodward-shutdown.target "$dest$units/bloodward-shutdown.target"
install -m644 -- "$repo"/resources/bloodward-portals.conf "$dest$portals/bloodward-portals.conf"
# Desktop entries and systemd share this quoted-path syntax for ordinary paths.
while IFS= read -r line; do
    case "$line" in Exec=bloodward-session) printf 'Exec="%s/bloodward-session"\n' "$bin" ;; *) printf '%s\n' "$line" ;; esac
done < "$repo"/resources/bloodward.desktop > "$dest$entry"
while IFS= read -r line; do
    case "$line" in ExecStart=bloodward-session) printf 'ExecStart="%s/bloodward-session"\n' "$bin" ;; *) printf '%s\n' "$line" ;; esac
done < "$repo"/resources/bloodward.service > "$dest$units/bloodward.service"
if [ -z "$dest" ]; then
    printf 'If using the user units, run systemctl --user daemon-reload.\n'
    if [ -z "$prefix" ]; then
        printf 'To register Bloodward with your display manager, run:\n  sudo install -Dm644 -- %q %q\n' "$entry" "$sessions/bloodward.desktop"
    fi
fi
