# Installing & Using Bloodward

Prebuilt `x86_64` packages are published for **Ubuntu 26.04** (APT), **Arch Linux** (Pacman), **Fedora 44/45** (Copr), **Nix / NixOS**, and on the [GitHub Releases](https://github.com/swayward-wm/bloodward/releases) page.

## Ubuntu 26.04 (APT)

Signed APT repository (Ubuntu 26.04, `amd64` — requires Wayland 1.24+):

```sh
curl -fsSL https://martintrojer.github.io/apt/martintrojer.gpg \
  | sudo tee /usr/share/keyrings/martintrojer.gpg >/dev/null

cat <<'EOF' | sudo tee /etc/apt/sources.list.d/martintrojer.sources >/dev/null
Types: deb
URIs: https://martintrojer.github.io/apt
Suites: stable
Components: main
Signed-By: /usr/share/keyrings/martintrojer.gpg
EOF

sudo apt update
sudo apt install bloodward
```

## Arch Linux (Pacman)

Signed Pacman repository (works natively with `pacman`, `paru`, and `yay`):

```sh
curl -fsSL https://martintrojer.github.io/arch/martintrojer.asc | sudo pacman-key --add -
sudo pacman-key --lsign-key 93E2ECB818B105C553936FE2D588210C663CD427

cat <<'EOF' | sudo tee -a /etc/pacman.conf >/dev/null

[martintrojer]
Server = https://martintrojer.github.io/arch/$arch
EOF

sudo pacman -Syu bloodward
```

## Fedora 44 / 45 (Copr)

```sh
sudo dnf copr enable martintrojer/bloodward
sudo dnf install bloodward
```

## Nix / NixOS

Install the compositor and `bloodwardmsg` client into your profile:

```sh
nix profile install github:swayward-wm/bloodward
```

Or install Bloodward with `sway` and `swaymsg` drop-in compatibility aliases (mirroring `vtmux-as-tmux`):

```sh
nix profile install github:swayward-wm/bloodward#bloodward-as-sway
```

Install one package or the other, not both.

On NixOS, add `inputs.bloodward.packages.${system}.default` (or `.bloodward-as-sway`) to `services.displayManager.sessionPackages` and `environment.systemPackages` to expose the Wayland login session in greetd/SDDM/GDM. The flake's `overlays.default` provides both `bloodward` and `bloodward-as-sway`.

## Manual & System Install

Build from source inside the dev shell and run the session installer:

```sh
nix develop -c blood build bloodward.main --release -o build/bloodward
./contrib/install-session.sh build/bloodward
```

`contrib/install-session.sh` installs the launcher, `bloodwardmsg` alias, optional systemd user units, and portal configuration under your home directory, and prints the `sudo install` command to register the greeter entry.

- `--prefix /usr/local` installs the greeter entry alongside the binary, units, and portals.
- `DESTDIR=/staging` stages files without altering runtime paths.
- `--uninstall` removes the installed files (pass the same `--prefix` / `DESTDIR` if used) without touching your Sway/Bloodward config.

Install `Xwayland` and `xdg-desktop-portal-{wlr,gtk}` separately if needed. For systemd user portals, import the session environment from your config:

```
exec dbus-update-activation-environment --systemd WAYLAND_DISPLAY SWAYSOCK XDG_CURRENT_DESKTOP
```

## Config Discovery

An explicit `bloodward -c PATH` bypasses discovery completely. Otherwise Bloodward loads the first readable regular file (resolving symlinks) in this order:

1. `$XDG_CONFIG_HOME/bloodward/config` (optional Bloodward-specific override)
2. `$HOME/.sway/config`
3. `$XDG_CONFIG_HOME/sway/config`
4. `$HOME/.i3/config`
5. `$XDG_CONFIG_HOME/i3/config`
6. `/etc/sway/config`
7. `/etc/i3/config`

When `XDG_CONFIG_HOME` is unset or empty, it defaults to `$HOME/.config`. Unreadable candidates are skipped. With no config file found, Bloodward starts with built-in defaults; `bloodward -C` / `--validate` uses the same search order and requires a file.

Standard Sway launcher flags (`-c`, `-C`, `-v`, `-d`, `-V`, `--unsupported-gpu`, `--get-socketpath`) are accepted.

## IPC Client (`bloodwardmsg` / `swaymsg`)

```sh
bloodwardmsg -t get_version
bloodwardmsg -rt get_workspaces
bloodwardmsg -s /path/to/socket -p -t get_outputs
bloodwardmsg -mt subscribe '["workspace"]'
```

`bloodwardmsg` (and the `swaymsg` alias in `bloodward-as-sway`) is the same binary dispatched by `argv[0]`.

- `-s PATH` overrides `SWAYSOCK`, then `I3SOCK`.
- `-r` / `--raw` emits wire JSON; `-p` / `--pretty` indents JSON; `-q` / `--quiet` suppresses output.
- `-m` / `--monitor` keeps streaming subscription events.
- Exit codes: **0** success, **1** usage/socket/invalid-reply error, **2** valid reply reporting command failure.

## Development & Verification Gates

```sh
nix develop
blood check && blood lint
BLOOD_NO_VERDICT_CACHE=1 blood test
BLOOD_NO_VERDICT_CACHE=1 blood test --asan
WLR_BACKENDS=headless scripts/verify-gates.sh
```

See [DESIGN.md](DESIGN.md) for architecture, formal verification details, and raw benchmark data, and [PLAN.md](PLAN.md) for protocol scope and documented Sway 1.12 deviations.
