# bloodward

**Compact, formally verified, drop-in Sway 1.12 replacement written in Blood**

Bloodward reads native Sway config and speaks `SWAYSOCK` IPC. It uses no
wlroots, Smithay, or C compositor library; standard Linux libraries sit behind
an at-most-400-line C shim. The implementation is in [Blood](https://blood-lang.org/),
with a hard ceiling of fewer than 35,000 hand-written lines.

## Install and use

```sh
nix profile install github:swayward-wm/bloodward
# Or install the same compositor with `sway` and `swaymsg` compatibility names:
nix profile install github:swayward-wm/bloodward#bloodward-as-sway
```

Install one package or the other, not both. On NixOS, add the chosen package to
`services.displayManager.sessionPackages` to expose its login entries. The flake's
`overlays.default` provides `bloodward` and `bloodward-as-sway`.

Without Nix profile installation, build with `nix develop -c blood build
bloodward.main --release -o build/bloodward` and run `contrib/install-session.sh`
(or pass an existing binary). It installs the launcher, client alias, optional
systemd user units, and portal preferences under your home directory. Run the
printed `sudo install` command to register the greeter entry. `--uninstall`
removes the user files and prints how to remove the greeter entry; neither mode
changes your compositor config. Install Xwayland and the GTK/wlr portal backends
separately if you use them. If your portals run as systemd user services, import
this session's environment from your Sway config, e.g.
`exec dbus-update-activation-environment --systemd WAYLAND_DISPLAY SWAYSOCK XDG_CURRENT_DESKTOP`.

For a system-style install, pass `--prefix /usr/local` to install the greeter
entry along with the binary, units, and portals. Set `DESTDIR` to stage those
files elsewhere without changing their runtime paths. Pass the same prefix
and staging directory to `--uninstall`.

### Config discovery

An explicit `bloodward -c PATH` bypasses discovery completely. Otherwise Bloodward
uses the first readable regular file in this order:

1. `$XDG_CONFIG_HOME/bloodward/config`
2. `$HOME/.sway/config`
3. `$XDG_CONFIG_HOME/sway/config`
4. `$HOME/.i3/config`
5. `$XDG_CONFIG_HOME/i3/config`
6. `/etc/sway/config`
7. `/etc/i3/config`

If `XDG_CONFIG_HOME` is unset or empty, it defaults to `$HOME/.config`.
With no file, Bloodward starts with built-in settings. `bloodward -C` validates
using the same lookup and requires a file.

### IPC client

```sh
bloodwardmsg -t get_version
bloodwardmsg -r -t get_workspaces
bloodwardmsg -s /path/to/socket -p -t get_outputs
bloodwardmsg -m -t subscribe '["workspace"]'
```

`bloodwardmsg` (and the optional `swaymsg` alias) is the same executable,
dispatched by its invocation name. `-s` overrides `SWAYSOCK`, then `I3SOCK`.
`-r` emits the wire JSON, `-p` indents JSON, and `-q` suppresses output without
changing status: **0** for success, **1** for usage, socket or invalid-reply
errors, and **2** for a valid reply reporting failure. Subscriptions print one
event, or keep listening with `-m`.

## Verification and compatibility

The 109-line [session-lock proof](tests/verify/session_lock_tests.blood) explores
**2,155 reachable states** and checks four race witnesses, including unlock →
in-flight normal KMS flip → relock B. `Spec.conform` runs against production
`LockGate` and `drm.invalidate_cover`, catching six lockscreen CVE-style mutants.
This verifies the bounded model and production reducer, not arbitrary hardware or
Wayland clients. See the [full ten-spec table](docs/DESIGN.md#formal-verification).

The real **242-file i3 X11 suite** recorded **1,666 passing assertions** for
Bloodward vs **1,641** for Sway 1.12. That is not perfect compatibility: one
stable assertion that passes in Sway is intentionally not supported. See the
[full IPC oracle and i3 scorecard](docs/DESIGN.md#compatibility-scorecard) and the
[measured size and idle comparison](docs/DESIGN.md#measured-comparison), which
uses the Swayward 26.12.1 release build (29.9 MiB stripped).

## Development

```sh
nix develop
blood check && blood lint
BLOOD_NO_VERDICT_CACHE=1 blood test
WLR_BACKENDS=headless scripts/verify-gates.sh
```

See [Design](docs/DESIGN.md) for the architecture and [Plan](docs/PLAN.md) for
protocol scope, known differences and verification commands.
