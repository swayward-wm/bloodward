# bloodward

The **suckless** Sway-compatible tiling Wayland compositor, written in
[Blood](https://blood-lang.org/) and verified against
[sway-ipc-oracle](https://github.com/swayward-wm/sway-ipc-oracle).

Within `swayward-wm`, **`swayward`** is the maximalist evolution of Sway (niri
fork, animations, GNOME portal/PipeWire, a11y, KDL), while **`bloodward`** is
the opposite path: tiny (~25–35k LOC), auditable, low-RAM, low-CPU, speaking
native Sway config and `SWAYSOCK` IPC.

- **All-in on Blood:** no `wlroots`, no `Smithay`, no C compositor library—only
  standard Linux C system libraries behind a ≤400 LOC C FFI trampoline.
- **Core-only Blood deps:** Blood `std` + first-party `pkg/` (`regex`, `xml`).
- **Native Sway:** `~/.config/sway/config` syntax, `SWAYSOCK` IPC, and a strict
  Sway 1.12 protocol subset (nothing outside Sway).

See **[docs/DESIGN.md](docs/DESIGN.md)** for first principles, reference
triangulation, protocol scope, toolchain evolution, and milestones.

## Development environment

Requires Nix with flakes enabled (and optionally `direnv`):

```sh
direnv allow      # or: nix develop
blood --version
```
