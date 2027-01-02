#!/usr/bin/env bash
# Run on Arch Linux with the locally built binary.
set -euo pipefail
# shellcheck source=packaging/package.env
source packaging/package.env
version=${1#v}
version=${version//-/.}-1
out=${2:?usage: build-pkg.sh VERSION OUT_DIR}
arch=$(uname -m)
root=$(mktemp -d)
trap 'rm -rf "$root"' EXIT
packaging/stage.sh "$root" build/bloodward
{
  printf '%s
' "pkgname = $PKG_NAME" "pkgbase = $PKG_NAME" "pkgver = $version"     "pkgdesc = $PKG_SUMMARY" "url = https://github.com/$PKG_REPO" "arch = $arch"     "builddate = $(date +%s)" "size = $(du -sb "$root/usr" | cut -f1)"     "packager = Bloodward contributors" "license = $PKG_SPDX_LICENSES"
  read -r -a deps <<<"$PKG_ARCH_DEPENDS"
  printf 'depend = %s
' "${deps[@]}"
  printf 'optdepend = %s
' 'xorg-xwayland: X11 client support'     'xdg-desktop-portal-wlr: screencast portal' 'xdg-desktop-portal-gtk: desktop portals'
} >"$root/.PKGINFO"
mkdir -p "$out"
tar --owner=0 --group=0 -C "$root" -cf - .PKGINFO usr | zstd -q -f -o "$out/$PKG_NAME-$version-$arch.pkg.tar.zst"
