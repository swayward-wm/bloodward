#!/usr/bin/env bash
# Render on the target Fedora release; Source0 is the staged distro payload.
set -euo pipefail
# shellcheck source=packaging/package.env
source packaging/package.env
version=${1#v}
version=${version//-/\~}
fedora=$(rpm -E '%fedora')
arch=$(uname -m)
cat <<EOF
%global debug_package %{nil}
Name: $PKG_NAME
Version: $version
Release: 1%{?dist}
Summary: $PKG_SUMMARY
License: $PKG_SPDX_LICENSES
URL: https://github.com/$PKG_REPO
ExclusiveArch: $arch
BuildRequires: systemd-rpm-macros
Source0: $PKG_NAME-fedora$fedora-$arch.tar.gz
Recommends: xorg-x11-server-Xwayland, xdg-desktop-portal-wlr, xdg-desktop-portal-gtk

%description
$PKG_SUMMARY.

%prep
%setup -q -c -T -a 0
%install
%if %{fedora} != $fedora
exit 1 # Do not wrap a binary built for a different Fedora release.
%endif
mkdir -p %{buildroot}
cp -a usr %{buildroot}/

%files
%{_bindir}/bloodward*
%{_userunitdir}/bloodward*
%{_datadir}/wayland-sessions/bloodward.desktop
%{_datadir}/xdg-desktop-portal/bloodward-portals.conf
%doc %{_docdir}/bloodward
EOF
if [[ -f LICENSE ]]; then
  printf '%%license %%{_datadir}/licenses/bloodward/LICENSE
'
fi
