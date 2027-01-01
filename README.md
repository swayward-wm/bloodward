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
- **Core-only Blood deps:** Blood `std` + first-party `pkg/` (`regex`; `verify` for tests
  only; `xml` for the bindings generator only).
- **Native Sway:** `~/.config/sway/config` syntax, `SWAYSOCK` IPC, and a strict
  Sway 1.12 protocol subset (nothing outside Sway).

## How small?

| Codebase | Production | Tests and verification | Total | What you get |
|---|---:|---:|---:|---|
| `oxwc` + `owl` | ~17.5k (`owl` 13.4k, `oxwc` 4.0k) | ~0 | **~17.5k** | dwm-style tiling, Lua config, tiny IPC, 21 protocols, Xwayland |
| **`bloodward`** (cap) | ~30.1k (`shim.c` ≤0.4k) | ~3.6k | **≤33.7k** (hard ceiling 35k) | Full i3/Sway tree and transactions, one parser for Sway config and ~90 commands with criteria, `SWAYSOCK` IPC, 23 Sway protocols, DRM/GLES2, Xwayland |
| `sway` + `wlroots` | ~160.5k (`sway` 53.7k, `wlroots` 106.8k) | not split out | **~160.5k** (~5x) | The reference |
| `swayward`, without Smithay | ~140k | ~70k | **~210k+** (~6–7x) | The maximalist track |

Physical lines. The `oxwc` row leaves out its 1.9k-line bar and its vendored Lua (~28.7k).
`bloodward`'s row is the [plan](docs/PLAN.md)'s cap, not a measurement: nothing is built yet.
Its verification lines are `pkg/verify` models, contract tests and harness.

See **[docs/DESIGN.md](docs/DESIGN.md)** for first principles, reference
triangulation, protocol scope, toolchain evolution, and milestones.

## Development environment

Requires Nix with flakes enabled (and optionally `direnv`):

```sh
direnv allow      # or: nix develop
blood --version
```
