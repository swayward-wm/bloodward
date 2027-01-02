# bloodward — Design & First Principles

**Compact, formally verified, drop-in Sway 1.12 replacement written in Blood**

Bloodward uses [Blood](https://blood-lang.org/) and measures Sway compatibility
against [sway-ipc-oracle](https://github.com/swayward-wm/sway-ipc-oracle).

---

## 0. Dual-Track Positioning (`swayward-wm` Org)

The `swayward-wm` organization intentionally provides **two opposite paths**
for evolving Sway, both measured by the same `sway-ipc-oracle`:

- **`swayward`** *(niri fork, Rust/Smithay)* — the **maximalist** path:
  animations, GNOME screencast portal/PipeWire, AccessKit accessibility, KDL
  config, rich UI overlays, multi-GPU, size no object.
- **`bloodward`** *(from scratch, Blood)* — the compact path: an auditable
  compositor with native Sway config and `SWAYSOCK` IPC, no wlroots or Smithay.

### Measured comparison

Single x86_64 Linux host, one headless output, empty config, after a 3-second
settle. Resident memory is `/proc/PID/status` (`VmRSS`) and `smaps_rollup`
(`Private_Dirty`). Idle CPU/wakeups are measured over ten idle seconds via
`/proc/PID/stat` ticks and `strace` poll-family syscalls. Binary sizes are for
the compositor ELF only after `strip`, excluding wrappers, helpers, and shared
libraries. The two CPU benchmarks run against **20 live tiled Wayland windows**
(`xdg-toplevel-fixture`): `1,000 × GET_TREE` (pure tree traversal + JSON IPC
serialization) and a `1,000`-command layout/tree/criteria storm (`splitv`,
`splith`, `layout toggle tabbed split`, `focus next`, `resize grow/shrink`,
`mark`, `[con_mark] focus`, `floating toggle` × 100).

| Compositor / source | Source LOC | Stripped ELF | Idle RSS / Dirty | 20-win RSS / Dirty | Idle ticks / polls (10 s) | `1,000 × GET_TREE` (wall / CPU) | `1,000` Layout Storm (wall / CPU) |
|---|---:|---:|---:|---:|---:|---:|---:|
| Bloodward 0.1.0 (`--opt 3 --lto thin`) | 33,633 | 2.6 MiB (2,754,736 B) | 20.2 / 3.1 MiB (20,732 / 3,184 KiB) | 21.1 / 3.8 MiB (21,620 / 3,880 KiB) | 0 / 0 | 53.2 ms / 40 ms (18,799 q/s) | 46.1 ms / 50 ms |
| Sway 1.12 (`sway-unwrapped`, pixman) | 53,500 | 0.6 MiB (637,712 B) | 24.5 / 6.9 MiB (25,100 / 7,100 KiB) | 27.3 / 9.0 MiB (27,976 / 9,256 KiB) | 0 / 0 | 591.5 ms / 560 ms (1,691 q/s) | 3,720.3 ms / 3,640 ms |
| [SwayFX 0.6.1](https://github.com/WillPower3309/swayfx) (`swayfx-unwrapped`, pixman) | 55,755 | 0.6 MiB (666,464 B) | 98.9 / 22.7 MiB (101,280 / 23,208 KiB) | 102.6 / 25.7 MiB (105,052 / 26,336 KiB) | 0 / 0 | 318.8 ms / 300 ms (3,137 q/s) | 2,103.0 ms / 2,080 ms |
| Swayward 26.12 (`6f85012`, Nix release) | 216,931 | 29.9 MiB (31,335,712 B) | 42.4 / 6.4 MiB (43,464 / 6,568 KiB) | 45.0 / 8.5 MiB (46,060 / 8,672 KiB) | 1 / 0 | 581.1 ms / 580 ms (1,721 q/s) | 3,244.9 ms / 3,230 ms |

The Bloodward count follows `scripts/verify-gates.sh` (`.blood`, `.c`, `.h`,
`.sh`, excluding generated `src/wl/gen.blood`). Other counts are physical lines
in tracked `.c`, `.h`, `.rs`, and `.sh` files and exclude separately built
wlroots/scenefx/Smithay. Bloodward's `--opt s` build strips to **2.0 MiB**
(2,048,840 B). In headless mode, Sway and SwayFX with `WLR_RENDERER=pixman`
software-repaint pixman buffers during the layout storm whereas Bloodward skips
headless GPU rendering; `1,000 × GET_TREE` performs zero repaints on all four
compositors and isolates pure tree traversal and JSON IPC serialization.

### Formal verification

The 109-line [session-lock spec](../tests/verify/session_lock_tests.blood)
exhausts **2,155 reachable states**. It requires four race witnesses: unlock →
in-flight normal KMS flip → relock B, a stale lock flip in flight, an output
coming on during a lock, and a replacement locker taking over an abandoned lock.
`Spec.conform` drives real production `LockGate` and `drm.invalidate_cover`.
Both the model invariants and the production conformance adapter catch six
lockscreen CVE-style mutants: normal/stale flips counting as cover, early
`locked`, single-output cover, disconnect-to-unlock and normal desktop while
locked. The proof is bounded to the modeled transitions; hardware presentation
and protocol transport are also checked at their own boundaries.

| `pkg/verify` spec | What it checks |
|---|---|
| [xdg transaction](../tests/verify/transaction_tests.blood) | Matching ack **and** commit; immutable in-flight epoch, liveness at timeout, pin cleanup. |
| [X11 transaction](../tests/verify/transaction_tests.blood) | Matching committed geometry for X11 waiters, including position-only moves. |
| [xdg-shell lifecycle](../tests/verify/xdg_shell_tests.blood) | Configure acknowledgement, parent mapping, size limits and unmap. |
| [Tree reparent/lifecycle](../tests/verify/tree_reparent_tests.blood) | No cycles, duplicate ownership or stale focus/mark after destruction. |
| [Tree focus/seats](../tests/verify/tree_focus_tests.blood) | Parent focus preserves leaf history, separate seats, correct split history. |
| [Tree scratch/fullscreen](../tests/verify/tree_scratch_tests.blood) | Shown vs hidden scratch placement, IPC ownership, fullscreen scope. |
| [Tree output/sticky](../tests/verify/tree_outputs_tests.blood) | Output evacuation/restoration and sticky placement with a surviving output. |
| [Config reload](../tests/verify/config_reload_tests.blood) | Last complete config and coherent publication across reload commands. |
| [Session lock](../tests/verify/session_lock_tests.blood) | Only the current lock frame counts; owner death never unlocks. |
| [Xwayland pairing](../tests/verify/xwl_pairing_tests.blood) | One live partner per endpoint despite socket interleavings, stale identity, and early buffers. |

Tape checks also exercise the command lexer, IPC framer and criteria parser
across generated inputs. See [verification design](specs/04-blood-pillars.md)
for model domains, mutation checks and limits.

### Compatibility scorecard

`sway-ipc-oracle`, recorded on Phase 4's `p4-i3-suite` revision (`8bd1346`):

| Corpus | Match | Mismatch |
|---|---:|---:|
| State | 4,981 | 6 |
| Events | 45 | 0 |
| i3-derived | 4,160 | 0 |
| Random v1 | 499 | 1 |
| Random v2 | 999 | 1 |
| Random v3 | 32 | 0 |
| Command fuzz | 449 | 0 |
| Wire fuzz | 12 | 4 |

The separate O3 run uses the real 242-file i3 suite over X11/Xwayland, not the
Wayland `i3-derived` corpus:

| Compositor | Pass | Fail | Skip | Unreached |
|---|---:|---:|---:|---:|
| Sway 1.12 (committed baseline) | 1,641 | 667 | 20 | 1,401 |
| Bloodward before `p4-i3-suite` | 1,651 | 628 | 20 | 1,456 |
| Bloodward at `p4-i3-suite` | 1,666 | 665 | 20 | 1,404 |

The first 128 files agreed across two serial runs; the remaining 114 ran once
in four shards. Bloodward missed one of 1,517 stable Sway passes (`include`
does not perform shell command substitution). Higher aggregate pass count is
not a substitute for checking those stable assertions. We don't copy
crystal-clear Sway bugs; in grey areas we favor matching pinned Sway 1.12.
See the [oracle gate and approved deviations](PLAN.md#52-oracle-rungs) for details.

---

## 1. First Principles

1. **Tiny is the hard constraint (~25–35k LOC ceiling).**
   - `oxwc` / `dwm`'s entire appeal is that one person can read and understand
     the whole codebase. If `bloodward` balloons to 80–100k LOC, it loses its
     reason to exist alongside `sway` and `swayward`.
   - Wherever full Sway 1.12 feature/protocol breadth collides with the LOC
     budget, **tiny wins**: we make explicit, documented cuts rather than
     quietly letting complexity sprawl.

2. **Native Sway config, `SWAYSOCK` IPC, and strict Sway protocol subset.**
   - Same CLI (`bloodward -c <config>`), same Sway config syntax (one unified
     parser for both config files and `RUN_COMMAND`), same `SWAYSOCK` binary
     IPC (`i3-ipc`), measured continuously against `sway-ipc-oracle` via
     `SwayAdapter` with zero config translation.
   - **Nothing outside Sway 1.12:** do *not* add protocols Sway does not
     implement (no `ext-workspace-v1`, `ext-background-effect-v1`, `xx-hotkey`,
     `pointer-warp-v1`, `mutter-x11-interop`, PipeWire/GNOME D-Bus
     screencasting, or AccessKit).

3. **All-in on Blood + minimal C FFI trampoline (~200–400 LOC).**
   - No `wlroots`, no `Smithay`, no C compositor library (`owl`).
   - All compositor logic, Wayland protocol state machines, DRM/KMS/GLES2
     rendering, input, i3 tree, Sway config/command parser, and IPC are written
     in Blood.
   - Only standard Linux C system libraries are linked (`libwayland-server`,
     `libdrm`, `libgbm`, `EGL`, `GLES2`, `libinput`, `libudev`, `libseat`,
     `libdisplay-info`, `libxkbcommon`, `libxcb` + `xcb-icccm`/`xcb-ewmh`,
     `libXcursor`, `cairo`, `pangocairo`).
   - **Explicit C trampoline exception (`src/ffi/shim.c`, hard cap ≤400 LOC):**
     Blood `0.0.30` cannot pass `@c_fn` function pointers to C, so C registers
     the callbacks and calls Blood's exported symbols by name. Two things must
     also happen inside libwayland's dispatch: creating `new_id` resources, and
     interposing `wl_display.sync` so `done` cannot overtake queued events.
     `wl_list`/`wl_signal` are inline helpers and macros, so they stay in C too.
     Variadic C imports do work in `0.0.30` and are not a reason for the shim.
     Zero WM logic in C. See [01 §3](specs/01-ffi-wayland.md).

4. **Core-only Blood dependencies.**
   - Stay on Blood's built-in `std` + top-level core namespaces (`cli`,
     `std.json`, `std.sys.{Poll,Unix,Process,Signals,TimerHeap}`, `std.ffi`,
     `std.mem.Arena`, `std.arena`, `std.r#test`, `std.sim`).
   - Only first-party packages from `anomalyco/blood/pkg`:
     - `regex` (runtime: Sway criteria `[app_id=... title=...]` and
       `for_window`/`assign`)
     - `verify` (`blood pkg add verify --test`: model checking and properties;
       never linked into the compositor)
     - `xml` (only in the standalone `tools/wlgen` package: Wayland XML → Blood
       bindings)
   - No third-party packages.

5. **Small binary, low memory, low CPU — real budgets.**
   - **Binary size:** Lean release executable (`blood build --opt 3 --lto thin`
     with `clang` + `ld.lld`; evaluate `--opt s`/`z` too).
   - **Memory footprint:** No GC, flat generational `std.SlotMap` storage
     (ships in Blood `0.0.30`; no in-tree slot map), scoped
     `service std.mem.Arena` scratch allocation for layout/JSON/command passes
     to avoid heap churn.
   - **CPU efficiency:** Event-driven `std.sys.Poll` loop (zero idle wakeups),
     damage-tracked rendering, zero-allocation hot paths, tracked with
     `blood profile` and pure-function `blood bench` microbenchmarks.

---

## 2. Reference Triangulation & Source Anchors

We triangulate across four local reference codebases rather than porting any
single one blindly:

| Reference | Role |
|---|---|
| **`sway`** (`~/hacking/sway`) | **Behavioral ground truth:** container tree invariants, transactions, config/command grammar, IPC JSON schema, Sway 1.12 protocol list. |
| **`wlroots`** (`~/hacking/wlroots`) | **Protocol & hardware mechanics:** Wayland protocol state machines, DRM/KMS/GBM/dmabuf/input/Xwayland edge cases. |
| **`oxwc` / `owl`** (`~/hacking/oxwc/lib/owl`) | **Minimalism reference:** how to build DRM/GLES2, libinput/libseat, Xwayland, and ~21 Wayland protocols in ~13k LOC without `wlroots`'s abstraction layers. |
| **`swayward`** (`~/hacking/swayward-wm/swayward`) | **Oracle-hardened safe-language reference:** subtle edge cases already surfaced by `sway-ipc-oracle` and the i3 test suite. |

### Source Anchor Convention

Non-obvious behavioral rules, protocol state machines, and Sway quirks carry
inline source anchors:

```blood
// ref: sway/tree/container.c:container_create
// ref: wlroots/types/xdg_shell/wlr_xdg_toplevel.c:xdg_toplevel_handle_set_min_size
// ref: owl/src/render.c:owl_render_output
// ref: swayward/src/layout/tiling_tree/movement.rs:move_in_direction
```

---

## 3. Blood `0.0.30` Architecture & Event-Loop Reality

Designed around how Blood `0.0.30` actually works (verified against the
compiler):

- **Callback boundary (C → Blood queue):**
  `@c_fn` exports in Blood `0.0.30` may only declare `extern service` needs—they
  cannot directly invoke Blood effects (`Backend`, `Clock`, `std.mem.Arena`).
  Therefore, `src/ffi/shim.c` callbacks create any `new_id` resource, then
  enqueue the raw Wayland/input/DRM event into one of two swapped, growable
  buffers (accessed via `std.hot` opaque handle; never a ring that can drop). The
  pure-Blood outer `std.sys.Poll` event loop drains the queue with full access
  to Blood services, `service std.mem.Arena`, and typed state.
- **Generational storage is `std.SlotMap<T>`:**
  It supersedes the ~200 LOC in-tree slot map planned earlier. Typed
  `SlotMap.Key<T>` generations give safe container/workspace/output
  cross-references (parent, children, focus stacks, scratchpad, marks,
  transactions). `remove` swaps the last value into the gap, so every
  user-visible order lives in an explicit list of keys.
- **Unified Sway config & command parser:**
  One tokenizer + parser handles both `-c <config>` (`$var`, `include`,
  `{ ... }` blocks) and `SWAYSOCK` `RUN_COMMAND` + criteria (`pkg/regex`).
- **JSON & CLI derives:**
  `@derive(std.Json)` for `SWAYSOCK` payloads and `@derive(cli.Command)` for
  `bloodward` / `bloodwardmsg` CLI parsing.
- **Pure-function benchmarks (`blood bench`):**
  Because `blood bench` rejects benchmarks declaring `needs` services, tree
  layout, command parsing, criteria matching, and JSON serialization are kept
  pure so they can be benchmarked directly and tested with `std.r#test` +
  `std.sim`.

---

## 4. Target Module Layout & LOC Budget (~25–35k LOC)

```text
bloodward/
├── flake.nix               # Nix devShell: Blood 0.0.30 + clang + lld + system libs + oracle tools
├── docs/DESIGN.md          # This document
├── tools/
│   └── wlgen/              # Wayland protocol XML -> Blood bindings generator (pkg/xml)
└── src/
    ├── main.blood          # CLI (cli.Command), env setup, std.sys.Poll loop            (~0.5k)
    ├── ffi/
    │   ├── shim.c          # C callback registration, new_id + sync interposition       (≤0.4k)
    │   └── *.blood         # Thin extern service bindings for C system libs             (~1.5k)
    ├── wayland/            # wl_display, globals, surfaces, shm, seat, xkb, output      (~3–4k)
    ├── protocols/          # Sway protocol subset (~20–24 protocols)           (~4–5k)
    ├── backend/
    │   ├── headless.blood  # WLR_BACKENDS=headless (pure-geometry, last-first outputs)  (~0.5k)
    │   └── drm.blood       # libseat + libdrm + gbm + EGL + GLES2 + libinput            (~3–4k)
    ├── render/             # GLES2 compositing + Cairo/Pango titlebars & font metrics   (~1.5–2k)
    ├── tree/               # SlotMap + i3/sway tree, floating, scratchpad, transactions (~5–6k)
    ├── command/            # Unified Sway config + command parser, criteria, modes      (~4–5k)
    ├── ipc/                # SWAYSOCK server, i3-ipc framing, JSON replies, 9 events    (~2.5–3k)
    └── xwayland/           # Committed Phase 4 native Xwayland via libxcb               (~2–3k)
```

---

## 5. Sway 1.12 Protocol Scope (~20–24 Protocols)

Every protocol below is a **strict subset of Sway 1.12**. Full 38-protocol
parity (including HDR/Vulkan, tablets, IMEs, DRM leases) is explicitly cut to
stay below the 35,000 LOC ceiling.

### In Scope — Phase 1–3 (Core + Sway Daily-Driver Desktop)
- **Core Wayland:** `wl_compositor`, `wl_subcompositor`, `wl_shm`, `wl_seat`
  (with real `libxkbcommon` keymaps), `wl_output`, `wl_data_device`
- **Shell & decorations:** `xdg-shell` (`xdg_wm_base`, `xdg_surface`,
  `xdg_toplevel`, `xdg_popup`), `wlr-layer-shell-unstable-v1`,
  `xdg-output-unstable-v1`, `xdg-decoration-unstable-v1`,
  `kde-server-decoration`
- **Buffers & scaling:** `linux-dmabuf-unstable-v1`, `viewporter`,
  `fractional-scale-v1`, `single-pixel-buffer-v1`, `cursor-shape-v1`
- **Sway desktop ecosystem:**
  - `wlr-foreign-toplevel-management-unstable-v1` *(also used by oracle)*
  - `wlr-output-management-unstable-v1` (`kanshi`, `wlr-randr`)
  - `wlr-output-power-management-unstable-v1` (`wlopm` / `swayidle` DPMS)
  - `wlr-gamma-control-unstable-v1` (`wlsunset`, `gammastep`)
  - `wlr-screencopy-unstable-v1` (`grim`, `xdg-desktop-portal-wlr` — DRM/GLES2)
  - `ext-session-lock-v1` (`swaylock`)
  - `ext-idle-notify-v1`, `idle-inhibit-unstable-v1` (`swayidle`)
  - `wp-primary-selection-unstable-v1`, `wlr-data-control-unstable-v1`,
    `ext-data-control-v1` (`wl-clipboard`)
  - `xdg-activation-v1`, `presentation-time`
  - `relative-pointer-unstable-v1`, `pointer-constraints-unstable-v1`,
    `keyboard-shortcuts-inhibit-unstable-v1`

### Committed — Phase 4
- Native `Xwayland` (`libxcb` + `xcb-icccm`/`xcb-ewmh`) — unlocks the i3 X11
  test suite (242 files) and legacy X11 apps.

### Deferred / Optional (After Phase 4, Only Within LOC Budget)
- `xdg-foreign-v2`, `security-context-v1`, `pointer-gestures-v1`,
  `linux-drm-syncobj-v1`, `tearing-control-v1`.

### Explicitly Out of Scope
- `color-management-v1` / `wp_color_representation_v1` (HDR requires Vulkan or
  GLES3 + `lcms2`, incompatible with GLES2-only minimalism)
- `drm-lease-v1` (VR headsets), `tablet-unstable-v2` (drawing tablets),
  `text-input-unstable-v3` + `input-method-unstable-v2` (IMEs),
  `zwp-virtual-keyboard-v1` + `zwlr-virtual-pointer-v1`,
  `ext-image-copy-capture-v1`, `wlr-export-dmabuf-v1`, `alpha-modifier-v1`,
  `content-type-v1`, `xdg-toplevel-tag-v1`, `wl-fixes-v1`.
- Software/Pixman renderer (headless mode is pure-geometry for IPC/oracle
  testing; headless screencopy is out of scope).

---

## 6. Conformance Strategy (`sway-ipc-oracle`)

`bloodward` runs against `~/hacking/swayward-wm/oracle` using `SwayAdapter`
with zero config translation:

1. **Invocation & env:** `bloodward -c <config>` honoring
   `WLR_BACKENDS=headless`, `WLR_HEADLESS_OUTPUTS=N`, `SWAYSOCK=<path>`, and
   `XDG_RUNTIME_DIR=<dir>`.
2. **Headless output ordering:** Announce outputs **last-first**
   (`HEADLESS-N` .. `HEADLESS-1`) to match wlroots's headless backend and
   `SwayAdapter`'s multi-output workspace mapping.
3. **Phase 1–2 oracle prerequisites (do not defer to Phase 3):**
   - **Pango font metrics** (`config->font_height` via `pangocairo`) so
     `deco_rect.height` and `window_rect` in `GET_TREE` match Sway 1.12 on
     `font monospace 10` + `default_border normal 2`.
   - **Globals `foot` needs** (launched by `SwayAdapter.open_window`): it exits
     230 without `wl_subcompositor` or `wl_data_device_manager`, just as it does
     without `wl_seat`. Also send a real **`libxkbcommon` keymap memfd** on
     `wl_keyboard`: Sway does, and key input needs it.
   - **Configure/ack transaction barrier** matching Sway's commit semantics so
     `xdg-toplevel-fixture` and `foot` settle deterministically.
   - **`bar {}` config parsing** (`GET_BAR_CONFIG`) and `output * bg` handling.
4. **Corpora:**
   - Phase 1–2 targets 100% parity on the **Wayland sway-ipc corpora** (state
     scenarios, event streams, i3-derived states, random sequences, malformed
     commands, broken IPC framing).
   - Phase 4 (native Xwayland) unlocks the 242-file **i3 X11 test suite**.

---

## 7. Toolchain Evolution Strategy (Pre-Alpha Blood)

Blood is pre-alpha with no backward-compatibility guarantee before 1.0:

1. **Single pinned version in `flake.nix`:**
   - `bloodVersion` + per-arch SHA256s in `flake.nix` are the single source of
     truth. Upgrade on a deliberate cadence, skipping broken point releases.
2. **Atomic upgrade commits (`chore(blood): upgrade 0.0.X -> 0.0.Y`):**
   - Never mix compiler upgrades with feature work.
   - Runbook (matching `blood guide upgrading`):
     1. Ensure a clean git working tree.
     2. Bump `bloodVersion` + SHA256s in `flake.nix` from `SHA256SUMS.txt`.
     3. Read the release's `UPGRADE.md` and `api-diff.txt` assets.
     4. Enter the new `nix develop` shell and run `blood pkg update` **first**,
        then `blood rewrite --to <VERSION> --apply --allow-dirty` (steps 2
        and 4 leave the tree dirty, and it refuses a dirty tree without the
        flag). Review the diff.
     5. Gate on `blood check`, `blood test`, `blood lint`, and an oracle smoke
        run before committing.
3. **Churn insulation:**
   - Contain all `extern service` / C-ABI code inside `src/ffi/`.
   - Stay on `std` + first-party `pkg/{regex,verify,xml}` only (§1.4).
   - Keep total LOC ≤35k so even manual migrations stay quick.

---

## 8. Phased Milestones

[PLAN.md](PLAN.md) holds the unit DAG and the binding LOC caps. The per-phase LOC
figures below are early estimates.

- **Phase 0 — Toolchain & Wayland FFI Spike**
  - Nix `flake.nix` + `.envrc` with Blood `0.0.30`, `clang`, `lld`, and system
    libs *(done)*.
  - Initialize Blood package (`package.blood`), build `src/ffi/shim.c` +
    `tools/wlgen`, and prove a ~100-line Blood binary binds `wl_display`,
    registers a `wl_global` + `wl_dispatcher_func_t`, and accepts a real
    `wayland-client`.
- **Phase 1 — Headless Oracle Bring-Up (~3k LOC)**
  - `WLR_BACKENDS=headless` (last-first `HEADLESS-N..1`), `wl_compositor`,
    `wl_subcompositor`, `wl_shm`, `wl_data_device_manager`, `wl_output`,
    `wl_seat` + `libxkbcommon` keymap, `xdg-shell`,
    Pango font metrics, `SWAYSOCK` (`GET_VERSION`, `GET_TREE`, `RUN_COMMAND`,
    `exec`), skeleton `SlotMap` tree.
  - First live run against `sway-ipc-oracle`.
- **Phase 2 — Sway Tree, Command & IPC Parity (~12–15k LOC cumulative)**
  - Full i3/sway container tree, transactions, criteria (`pkg/regex`), unified
    Sway config + command parser, all 9 IPC events, `bar {}` config,
    `wlr-foreign-toplevel-management-v1`.
  - Drive Wayland `sway-ipc-oracle` mismatches toward zero.
- **Phase 3 — Bare-Metal Hardware (~22–28k LOC cumulative)**
  - `libseat` + `libdrm` + `gbm` + `EGL` + `GLES2`, `libinput`, Cairo/Pango
    titlebars & borders, remaining in-scope Sway protocols.
  - Daily-drivable Sway-compatible session on bare metal.
- **Phase 4 — Native Xwayland, Committed (~25–33k LOC cumulative)**
  - Native `Xwayland` via `libxcb` + `xcb-icccm`/`xcb-ewmh` to unlock legacy
    X11 apps and the i3 X11 conformance suite.
