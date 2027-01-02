# bloodward

**Compact, formally verified, drop-in Sway 1.12 replacement written in Blood**

> **Status: Early Beta.** Bloodward runs daily-driver bare-metal Wayland + Xwayland sessions (DRM/KMS, GLES2, libinput, fractional scaling, Waybar, kanshi, swaylock, Chrome, Ghostty) and passes 99.9% of the Sway IPC oracle and i3's 242-file X11 suite — but it is young and still gaining real-world hardware mileage.

![Bloodward running a live bare-metal Wayland session on NixOS (Chrome, Ghostty, Waybar, 4K at 1.5x scale)](docs/screenshot.png)

## What & Why

Sway is great, but modern compositors have quietly drifted toward 60k–250k+ lines of C or Rust split across giant compositor frameworks (`wlroots`, `scenefx`, `Smithay`).

**Bloodward** is an auditable, from-scratch Sway 1.12 replacement written in [Blood](https://blood-lang.org/) with a **hard ceiling of 35,000 hand-written lines** and **zero compositor framework dependencies** — no `wlroots`, no `Smithay`, no third-party packages; standard Linux libraries (`libdrm`, `libgbm`, `EGL`/`GLES2`, `libinput`, `libseat`, `libxcb`, `Pango`/`Cairo`) sit behind an at-most-400-line C shim (`398` lines today).

- **True drop-in:** reads your existing `~/.config/sway/config` unmodified, speaks `SWAYSOCK` IPC, ships multicall `bloodwardmsg` (and a `bloodward-as-sway` Nix package providing `sway` + `swaymsg`), and includes native rootless Xwayland with bidirectional `CLIPBOARD`/`PRIMARY` (`INCR`).
- **Proven compatibility:** **1,666 passing assertions** on i3's real 242-file X11 suite (vs **1,641** for pinned Sway 1.12) and **99.9%** agreement across `sway-ipc-oracle`'s 11,000+ cases (`i3-derived` 4,160/0, `events` 45/0, `command-fuzz` 449/0, `state` 4,981/6).
- **Tiny footprint & zero idle wakeups:** **2.0 MiB** stripped (`--opt s`) / **2.6 MiB** (`--opt 3`), **3.1 MiB** headless idle `Private_Dirty`, and **0** idle wakeups or CPU ticks over 10 seconds.

## Measured Comparison

Single x86_64 Linux host, headless 1-output session, empty config. CPU benchmarks run against **20 live tiled Wayland windows** (`xdg-toplevel-fixture`). Rounded for readability; exact byte/KiB measurements and methodology live in [docs/DESIGN.md](docs/DESIGN.md#measured-comparison).

| Compositor | Source LOC | Stripped ELF | Idle RSS / Dirty | 20-win RSS / Dirty | Idle wakeups (10 s) | `1,000 × GET_TREE` (20 win) | `1,000` Layout Storm (20 win) |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Bloodward 0.1.0** | **33.6k** | **2.6 MiB** *(2.0 `-Os`)* | **20 / 3.1 MiB** | **21 / 3.8 MiB** | **0** | **53 ms** *(18.8k q/s)* | **46 ms** |
| **Sway 1.12** | 53.5k *(+wlroots)* | 0.6 MiB *(+wlroots)* | 25 / 6.9 MiB | 27 / 9.0 MiB | 0 | 592 ms *(1.7k q/s)* | 3,720 ms |
| **SwayFX 0.6.1** | 55.8k *(+scenefx)* | 0.6 MiB *(+scenefx)* | 99 / 22.7 MiB | 103 / 25.7 MiB | 0 | 319 ms *(3.1k q/s)* | 2,103 ms |
| **Swayward 26.12** | 216.9k | 29.9 MiB | 42 / 6.4 MiB | 45 / 8.5 MiB | 0 *(1 tick)* | 581 ms *(1.7k q/s)* | 3,245 ms |

*Note: Sway and SwayFX link dynamically against separately built `wlroots`/`scenefx` and software-render pixman frames during headless layout storms; `1,000 × GET_TREE` measures pure tree traversal and JSON IPC serialization with zero repaints (where Bloodward is **6×–11× faster**).*

## Blood, Types & What "Formally Verified" Means

Bloodward leans heavily on Blood's type system, linear resource tracking, effect capabilities, and built-in model checker (`pkg/verify`):

- **Illegal states are unrepresentable:** protocol lifecycles, seat operations, lock phases, and Xwayland pairing are modeled as algebraic enums instead of boolean flags, and CLI/config/IPC inputs are parsed into typed structures at the boundary.
- **Exhaustive state-machine proofs bound to production code:** 10 critical concurrency and lifecycle state machines are modeled in `tests/verify/` and exhaustively checked via `Spec.conform` directly against the real production reducers — including the 109-line [session-lock proof](tests/verify/session_lock_tests.blood), which explores **2,155 reachable states**, checks 4 race witnesses (such as `unlock A → in-flight normal KMS flip → relock B`), and catches 6 classic lockscreen CVE mutants against production `LockGate` and `drm.invalidate_cover`. (Those same models also uncovered 4 real lockscreen/capture bugs when audited against `swayward`.)
- **Being honest about the boundary:** *"Formally verified"* does **not** mean the entire compositor is mathematically proved bug-free. What *is* formally verified are the **10 bounded state-machine models** (tree reparenting, focus, outputs, scratchpad, XDG shell FSM, XDG + X11 transaction barriers, config reload, session lock + DRM flip coverage, Xwayland serial/ID pairing) and their conformance to the production Blood reducers. The C FFI shim, Linux kernel DRM/KMS drivers, Mesa/GLES2, libinput, Xwayland, and arbitrary client behavior sit *outside* the formal proof and are covered by ASan/LSan, live Xwayland/Wayland wire tests, and the Sway/i3 oracles.

See the [full ten-spec table](docs/DESIGN.md#formal-verification) and [compatibility scorecard](docs/DESIGN.md#compatibility-scorecard).

## Quick Start

```sh
# Install bloodward + bloodwardmsg:
nix profile install github:swayward-wm/bloodward

# Or as a full drop-in providing `sway` and `swaymsg`:
nix profile install github:swayward-wm/bloodward#bloodward-as-sway
```

For NixOS session setup, manual/prefix installation, config discovery order, `bloodwardmsg` usage, and development commands, see **[docs/INSTALL.md](docs/INSTALL.md)**.

## License

Licensed under [GPL-3.0-or-later](LICENSE).
