#!/usr/bin/env bash
# Stage the package payload, sharing the system layout with manual installs.
set -euo pipefail
root=${1:?usage: stage.sh ROOT BINARY}
binary=${2:?usage: stage.sh ROOT BINARY}
DESTDIR="$root" contrib/install-session.sh --prefix /usr "$binary"
install -Dm644 README.md "$root/usr/share/doc/bloodward/README.md"
if [[ -f LICENSE ]]; then
  install -Dm644 LICENSE "$root/usr/share/licenses/bloodward/LICENSE"
fi
