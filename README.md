# bloodward

**Compact, formally verified, drop-in Sway 1.12 replacement written in Blood**

> **Status: Early Beta (`1.12.0-beta.1`).** Runs my daily-driver bare-metal Wayland + Xwayland session on NixOS (DRM/KMS, GLES2, libinput, fractional scaling, direct scanout, VRR, Waybar, kanshi, swaylock, Chrome, Ghostty) and passes [99.9% of `sway-ipc-oracle` and 1,666 assertions on i3's 242-file X11 suite](https://github.com/swayward-wm/sway-ipc-oracle/blob/main/docs/results.md#bloodward) — still young and short on broad GPU/hardware mileage.

![Bloodward running a live bare-metal Wayland session on NixOS (Chrome, Ghostty, Waybar, 4K at 1.5x scale)](docs/screenshot.png)

## What & Why

Sway is great, but Wayland compositors keep ballooning into 60k–250k+ lines of C or Rust stacked on top of huge frameworks (`wlroots`, `scenefx`, `Smithay`).

**Bloodward** is a from-scratch Sway 1.12 replacement written in [Blood](https://blood-lang.org/) with **zero compositor framework dependencies** — no `wlroots`, no `Smithay`, no third-party packages. Standard Linux libraries (`libdrm`, `libgbm`, `EGL`/`GLES2`, `libinput`, `libseat`, `libxcb`, `Pango`/`Cairo`) sit behind a 398-line C shim.

- **Drop-in Sway 1.12:** eats your existing `~/.config/sway/config` as-is, speaks `SWAYSOCK` IPC, ships multicall `bloodwardmsg` (plus a `bloodward-as-sway` Nix package providing `sway` + `swaymsg`), and runs native rootless Xwayland with bidirectional `CLIPBOARD`/`PRIMARY` (`INCR`).
- **Measured against the oracle:** [**1,666 passing assertions** on i3's real 242-file X11 suite (vs **1,641** for pinned Sway 1.12) and **99.9%** agreement across `sway-ipc-oracle`](https://github.com/swayward-wm/sway-ipc-oracle/blob/main/docs/results.md#bloodward) (`i3-derived` 4,160/0, `events` 45/0, `command-fuzz` 195/0, `random` 499/1, `state` 4,981/6 — all 6 state mismatches are documented Sway 1.12 bugs).
- **Small and quiet:** **2.0 MiB** stripped (`--opt s`) / **2.6 MiB** (`--opt 3`), **3.1 MiB** headless idle `Private_Dirty`, **6×–11× faster** `GET_TREE`, and **0** idle wakeups or CPU ticks over 10 seconds.

## Measured Comparison

Single x86_64 Linux host, headless 1-output session, empty config. CPU benchmarks run against **20 live tiled Wayland windows** (`xdg-toplevel-fixture`). Rounded for readability; exact byte/KiB measurements and methodology live in [docs/DESIGN.md](docs/DESIGN.md#measured-comparison).

| Compositor | Source LOC | Stripped ELF | Idle RSS / Dirty | 20-win RSS / Dirty | Idle wakeups (10 s) | `1,000 × GET_TREE` (20 win) | `1,000` Layout Storm (20 win) |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Bloodward 1.12.0-beta.1** | **33.6k** | **2.6 MiB** *(2.0 `-Os`)* | **20 / 3.1 MiB** | **21 / 3.8 MiB** | **0** | **53 ms** *(18.8k q/s)* | **46 ms** |
| **Sway 1.12** | 53.5k *(+wlroots)* | 0.6 MiB *(+wlroots)* | 25 / 6.9 MiB | 27 / 9.0 MiB | 0 | 592 ms *(1.7k q/s)* | 3,720 ms |
| **SwayFX 0.6.1** | 55.8k *(+scenefx)* | 0.6 MiB *(+scenefx)* | 99 / 22.7 MiB | 103 / 25.7 MiB | 0 | 319 ms *(3.1k q/s)* | 2,103 ms |
| **Swayward 26.12** | 216.9k | 29.9 MiB | 42 / 6.4 MiB | 45 / 8.5 MiB | 0 *(1 tick)* | 581 ms *(1.7k q/s)* | 3,245 ms |

*Note: Sway and SwayFX link dynamically against separately built `wlroots`/`scenefx` and software-render pixman frames during headless layout storms; `1,000 × GET_TREE` measures pure tree traversal and JSON IPC serialization with zero repaints (where Bloodward is **6×–11× faster**).*

## Blood, Types & What "Formally Verified" Means

Bloodward leans hard on Blood's type system, linear resource tracking, explicit effect capabilities, and built-in model checker (`pkg/verify`):

- **No boolean soup:** protocol lifecycles, seat operations, lock phases, and Xwayland pairing are algebraic enums instead of piles of booleans, and CLI/config/IPC inputs get parsed into typed values at the boundary.
- **Model-checked against the real reducers:** 10 ugly concurrency and lifecycle state machines live in `tests/verify/` and are exhaustively checked via `Spec.conform` directly against the production reducers — including the 109-line [session-lock proof](tests/verify/session_lock_tests.blood), which chews through **2,155 reachable states**, checks 4 race witnesses (like `unlock A → in-flight normal KMS flip → relock B`), and kills 6 classic lockscreen CVE mutants against production `LockGate` and `drm.invalidate_cover`. (Auditing those same models against `swayward` caught 4 real lockscreen/capture bugs.)
- **Where the proof stops:** *"Formally verified"* does **not** mean the whole compositor is proved bug-free. What *is* checked are the **10 bounded state-machine models** (tree reparenting, focus, outputs, scratchpad, XDG shell FSM, XDG + X11 transaction barriers, config reload, session lock + DRM flip coverage, Xwayland serial/ID pairing, direct scanout) and their conformance to the production Blood reducers. Kernel DRM/KMS drivers, Mesa/GLES2, libinput, Xwayland, arbitrary clients, and the 398-line C shim sit *outside* the proof and are covered by ASan/LSan, live Wayland/Xwayland wire tests, and the Sway/i3 oracles.

See the [full ten-spec table](docs/DESIGN.md#formal-verification) and [compatibility scorecard](docs/DESIGN.md#compatibility-scorecard).

## Install

Prebuilt `x86_64` packages are published for **Ubuntu 26.04** (APT), **Arch Linux** (Pacman), **Fedora 44/45** (Copr), **Nix / NixOS**, and as `.deb`/`.rpm`/`.pkg.tar.zst` assets on the [Releases page](https://github.com/swayward-wm/bloodward/releases).

```sh
# Nix (bloodward + bloodwardmsg):
nix profile install github:swayward-wm/bloodward

# Nix drop-in providing `sway` and `swaymsg`:
nix profile install github:swayward-wm/bloodward#bloodward-as-sway
```

See **[docs/INSTALL.md](docs/INSTALL.md)** for APT, Pacman, Copr, NixOS session setup, manual/prefix install, config discovery order, `bloodwardmsg` usage, and development commands.

## License

Licensed under [GPL-3.0-or-later](LICENSE).
