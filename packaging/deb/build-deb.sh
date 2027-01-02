#!/usr/bin/env bash
# Run on Ubuntu 26.04 with the locally built binary.
set -euo pipefail
# shellcheck source=packaging/package.env
source packaging/package.env
version=${1#v}
version=${version//-/\~}-1
out=${2:?usage: build-deb.sh VERSION OUT_DIR}
arch=$(dpkg --print-architecture)
root=$(mktemp -d)
trap 'rm -rf "$root"' EXIT
packaging/stage.sh "$root" build/bloodward
if [[ -f LICENSE ]]; then
  mv "$root/usr/share/licenses/$PKG_NAME/LICENSE" "$root/usr/share/doc/$PKG_NAME/copyright"
  rmdir "$root/usr/share/licenses/$PKG_NAME" "$root/usr/share/licenses"
fi
chmod 755 "$root"
mkdir -p "$root/DEBIAN" "$out"
cat >"$root/DEBIAN/control" <<EOF
Package: $PKG_NAME
Version: $version
Architecture: $arch
Maintainer: Bloodward contributors
Homepage: https://github.com/$PKG_REPO
Depends: $PKG_DEB_DEPENDS
Recommends: xwayland, xdg-desktop-portal-wlr, xdg-desktop-portal-gtk
Description: $PKG_SUMMARY
EOF
dpkg-deb --root-owner-group --build "$root" "$out/${PKG_NAME}_${version}_${arch}.deb"
