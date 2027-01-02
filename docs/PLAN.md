# bloodward: implementation plan (Phases 0–4)

This plan turns the four specs into one unit DAG with one LOC ledger and one set of
gates. It is ready to seed an implementation `mu3` workstream (§3).

- **What to build:** [01 FFI and Wayland](specs/01-ffi-wayland.md),
  [02 tree, commands, IPC](specs/02-tree-cmd-ipc.md),
  [03 hardware, protocols, Xwayland](specs/03-hw-protocols.md),
  [04 verification pillars](specs/04-blood-pillars.md).
- **Why:** [DESIGN.md](DESIGN.md).
- **Order, file ownership and LOC caps:** this document. Where it disagrees with a spec
  on those three things, this document wins. §1 settles the technical conflicts.

**Totals:** 38 units. Every hand-written line, tests included, is capped at **33,922**,
leaving **1,078** under the 35,000 ceiling (§4).

---

## 1. Conflicts between the specs, settled

| Topic | Specs say | Build this |
|---|---|---|
| Slot map | 02 specifies an in-tree `slot_map.blood`; 01 and 04 say use the standard one | `std.SlotMap<T>`. Its source meets 02's contract: stale keys are refused, and a slot whose generation wraps is never reused. `insert` traps past `u32.MAX` slots, which we accept. Give each node kind its own value type, because two maps of the same `T` hand out equal keys. |
| Event queue | 03 says a fixed-capacity ring; 01 says two swapped growable buffers | 01. Dropping a request desynchronises the protocol. |
| Resource setup | 03 says `wl_resource_set_implementation`; 01 uses one generic dispatcher | 01 |
| `wl_shm` storage | 03 calls `wl_shm_buffer_*`; 01 implements `wl_shm` itself, so those calls have no buffer to return | 01. `p3-wayland-full` makes pool bytes readable (risk R6). |
| `xdg-shell` location | 01: `src/wayland/`, 600 LOC; 03: `src/protocols/`, 620 LOC | `src/protocols/`, 620 LOC, counted once |
| Generated bindings | 03 excludes `src/protocols/gen/*`; 01 generates `src/wl/gen.blood` | `src/wl/gen.blood`, one file. 03's Gate 1 commands would count it; use §4's. |
| Core global versions | 03 lists Sway's; 01 starts lower on purpose | Start at 01's. `p3-wayland-full` raises them. |
| Property tests | 02 wants no new dependency; 04 uses `pkg/verify` | `verify`, in `test_deps` only |
| Test lane | 02 forces `--engine native`; tape tests default to the VM | Bare `blood test`, which picks a lane per test |
| Gate 4 launch | 03 used an undefined `--headless` flag (now corrected) | `WLR_BACKENDS=headless` |
| Build output | 02: `build/`; 03 used `target/` (now corrected) | `build/` |
| `main`'s namespace | 01 and 02 build `bloodward.main`; 03 assumed `bloodward.main.main` (now corrected) | `src/main.blood` declares `namespace bloodward`. With `namespace bloodward.main`, `blood build bloodward.main` exits 1. |
| Capture while locked | 03 allows `failed` or a lock-screen-only copy | `failed`, from the moment a lock is accepted |

Three pieces of work had no unit in any spec. They have one now:

- **Full core globals** (`p3-wayland-full`). 01 stops at headless needs; 03 assumes
  Sway's versions, pointer delivery and readable shm pools already exist.
- **Interactive seat operations** (`p3-seat-ops`). 02 parses `floating_modifier`,
  `tiling_drag`, `focus_follows_mouse` and `mouse_warping`; nothing acted on them.
- **Oracle adapters** (`p1-oracle`, `p4-i3-suite`). Both live in the oracle repository.

---

## 2. Gates used by every unit

Run from the repository root inside `nix develop`.

| Name | Command | Used by |
|---|---|---|
| **G0** | `blood check && blood test` | `p0-build`, `p0-shim`, `p0-wlgen`, `p1-tree-model` |
| **G1** | `blood check && blood test && blood lint` | everything else |
| **Landing** | `BLOOD_NO_VERDICT_CACHE=1 blood test`, then the unit's gate, then the LOC count (§4) | every unit, after its final rebase |

`blood test` exits 2 when a package has no tests, so `p0-build` ships one: `test
"bootstrap"` in `src/main.blood`. Later units keep it.

G0 omits lint because `blood lint` exits 1 on `unwired_export`: public code that tests
reach and production does not. Those four units land before their callers.

While working, rely on the defaults. `blood check` is incremental per function, and
`blood test` re-runs only tests whose dependencies changed. `blood test PATH|SYMBOL`
narrows to sibling tests and direct callers; `--all-reaching` widens it.

---

## 3. Unit DAG

Each unit owns the files it lists. "Extend" means an earlier unit in its own dependency
chain created the file. **Prod** is production lines added; **Other** is verification
suite, probes, gate scripts and benchmarks. Contract and golden tests come from a
per-phase allowance (§4.3). The names in `blood test -k` and `blood bench -k` filters are
part of each unit's contract: `blood test` exits 2 when nothing matches.

```mermaid
flowchart LR
  subgraph P0[Phase 0]
    p0-build
    p0-shim
    p0-wlgen
    p0-loop
  end
  subgraph P1[Phase 1]
    p1-surfaces
    p1-outputs-seat
    p1-xdg-shell
    p1-wayland-gate
    p1-tree-model
    p1-ipc
    p1-config
    p1-layout-txn
    p1-oracle
  end
  subgraph P2[Phase 2]
    p2-tree-core
    p2-tree-float
    p2-tree-arrange
    p2-cmd-registry
    p2-cmd-tree
    p2-cmd-config
    p2-ipc-schema
    p2-ipc-events
    p2-foreign-toplevel
    p2-gate
  end
  subgraph P3[Phase 3]
    p3-ffi
    p3-wayland-full
    p3-drm
    p3-render
    p3-input
    p3-seat-ops
    p3-proto-shell
    p3-proto-output
    p3-proto-desktop
    p3-gate
  end
  subgraph P4[Phase 4]
    p4-xwl-core
    p4-xwm
    p4-xwl-props
    p4-i3-suite
    p4-gate
  end
  p0-build --> p0-shim
  p0-build --> p0-wlgen
  p0-shim & p0-wlgen --> p0-loop
  p0-loop --> p1-surfaces
  p0-loop --> p1-outputs-seat
  p0-loop --> p1-xdg-shell
  p1-surfaces & p1-outputs-seat & p1-xdg-shell --> p1-wayland-gate
  p0-build --> p1-tree-model
  p0-loop & p1-tree-model --> p1-ipc
  p1-ipc --> p1-config
  p1-wayland-gate & p1-ipc --> p1-layout-txn
  p1-config & p1-layout-txn --> p1-oracle
  p1-oracle --> p2-tree-core
  p2-tree-core --> p2-tree-float
  p2-tree-float --> p2-tree-arrange
  p1-oracle --> p2-cmd-registry
  p2-tree-arrange & p2-cmd-registry --> p2-cmd-tree
  p2-cmd-registry --> p2-cmd-config
  p2-tree-arrange --> p2-ipc-schema
  p2-ipc-schema & p2-cmd-tree & p2-cmd-config --> p2-ipc-events
  p2-cmd-tree --> p2-foreign-toplevel
  p2-ipc-events & p2-foreign-toplevel --> p2-gate
  p2-gate --> p3-ffi
  p3-ffi --> p3-wayland-full
  p3-ffi --> p3-drm
  p3-drm & p3-wayland-full --> p3-render
  p3-render --> p3-input
  p3-input --> p3-seat-ops
  p3-render --> p3-proto-shell
  p3-render --> p3-proto-output
  p3-input --> p3-proto-desktop
  p3-seat-ops & p3-proto-shell & p3-proto-output & p3-proto-desktop --> p3-gate
  p3-gate --> p4-xwl-core
  p4-xwl-core --> p4-xwm
  p4-xwm --> p4-xwl-props
  p4-xwl-props --> p4-i3-suite
  p4-i3-suite --> p4-gate
```

The tables below are the authority; the graph is drawn from them.

**Files several units touch.** These rules keep parallel units from colliding:

- **Routes and stubs land first.** `p0-loop` (Phase 1 interfaces) and `p3-ffi` (Phase 3
  interfaces) add every protocol XML, one route in `src/wayland/server.blood` and one
  stub file per interface. `p2-cmd-registry` does the same for commands in
  `dispatch.blood`. Later units fill in their own file and leave the routes alone.
  `p2-foreign-toplevel` and `p4-xwl-core` each add one interface themselves.
- `src/wl/gen.blood`: never hand-merge it. Rebase, then run `tools/wlgen/generate.sh`.
- `src/ffi/shim.c`: after the `p0-build` stub, only `p0-shim`, `p3-ffi` and `p4-xwl-core`
  may edit it.
- `package.blood` (and the `package.lock` Blood writes from it): only the units below may
  edit it. Each one depends on the one before, so no two run at once. A unit that finds a
  symbol or library missing asks for it in the owning unit; it does not edit the file.

| Unit | Adds to `package.blood` | Lines |
|---|---|---:|
| `p0-build` | the manifest in 01 §2.1: `bw_*`, `xkb_*`, `free`, `memfd_create`; `wayland-server`, `xkbcommon` | in its 40 |
| `p1-tree-model` | `verify` in `test_deps` | 4 |
| `p1-layout-txn` | `symbols` and `libs` for Pango, PangoCairo, Cairo and GObject | 6 |
| `p2-cmd-registry` | `regex` in `deps` | 4 |
| `p3-ffi` | `symbols` and `libs` for libseat, libudev, libinput, libdrm, GBM, EGL, GLESv2, libdisplay-info and Xcursor. `p3-gate` dropped `mmap` and `munmap`, which nothing used | 20 |
| `p4-xwl-core` | `symbols` and `libs` for XCB, its ICCCM, EWMH and errors helpers; `p4-xwm` adds `xcb-composite` | 6 |

### 3.1 Phase 0: toolchain and FFI spike

| Unit | Spec | After | Files | Prod | Other |
|---|---|---|---|---:|---:|
| `p0-build` | 01 U0 | none | `flake.nix` (rpath, add `strace`), `package.blood`, stub `src/ffi/shim.c`, stub `src/main.blood` with `test "bootstrap"` | 40 | 0 |
| `p0-shim` | 01 U1 | `p0-build` | `src/ffi/shim.c` (352), `src/ffi/queue.blood` (90) | 442 | 0 |
| `p0-wlgen` | 01 U2 | `p0-build` | `tools/wlgen/**` (350), `src/wl/rt.blood` (80), generated `src/wl/gen.blood` | 430 | 0 |
| `p0-loop` | 01 U3 | `p0-shim`, `p0-wlgen` | `src/main.blood` (120), `src/wayland/server.blood` (130), `tests/probe.c`, `tests/run-client.sh` | 250 | 120 |

Verify, in addition to the unit's gate:

```sh
# p0-build: one test passes; the binary starts with no "cannot open shared object file"
blood test -k bootstrap
mkdir -p build && blood build bloodward.main -o build/bw && build/bw
# p0-shim
cc -std=c11 -O2 -Wall -Wextra -Werror -c src/ffi/shim.c -o /dev/null
test "$(wc -l < src/ffi/shim.c)" -le 400
blood test -k queue_swap
# p0-wlgen
tools/wlgen/generate.sh --check
(cd tools/wlgen && blood check && blood lint && blood test)
blood test -k decode
# p0-loop
tests/run-client.sh ./probe malformed
tests/run-client.sh ./probe shut-rd
```

`p0-build`'s stub shim exports `bw_open` and `bw_close` with the signatures in 01 Appendix
A, and `main` and the bootstrap test call only those. `p0-shim` can then replace the C file
without touching `src/main.blood`.

**Exit:** a real `wayland-client` binds a global, gets protocol errors in order, and
disconnects cleanly.

### 3.2 Phase 1: headless oracle bring-up

| Unit | Spec | After | Files | Prod | Other |
|---|---|---|---|---:|---:|
| `p1-surfaces` | 01 U4 | `p0-loop` | `src/wayland/{compositor,subcompositor,shm}.blood` | 450 | 0 |
| `p1-outputs-seat` | 01 U5 | `p0-loop` | `src/backend/headless.blood` (150), `src/wayland/{output,seat,xkb,data_device}.blood` (350) | 500 | 0 |
| `p1-xdg-shell` | 01 U6, 03 #1 | `p0-loop` | `src/protocols/{xdg_shell,xdg_popup}.blood` | 620 | 0 |
| `p1-wayland-gate` | 01 U7 | `p1-surfaces`, `p1-outputs-seat`, `p1-xdg-shell` | `tests/gate.sh` | 0 | 100 |
| `p1-tree-model` | 02 1A, 04 §1 | `p0-build` | `src/tree/model.blood`, `tests/verify/{support,tree_reparent}_tests.blood`; `package.blood` (4) | 554 | 180 |
| `p1-ipc` | 02 1B, 04 §5 | `p0-loop`, `p1-tree-model` | `src/ipc/{frame,server,replies}.blood` (850), `src/command/session.blood` (250), extend `src/main.blood` (100), `tests/verify/ipc_frame_tests.blood` | 1,200 | 70 |
| `p1-config` | 02 1C | `p1-ipc` | `src/command/{lexer,config}.blood`, `tests/verify/lexer_tests.blood` | 650 | 85 |
| `p1-layout-txn` | 02 1C, 04 §1 | `p1-wayland-gate`, `p1-ipc` | `src/ffi/pango.blood` (150), `src/tree/{arrange,transaction}.blood` (800), `tests/verify/transaction_tests.blood`, `package.blood` (6) | 956 | 80 |
| `p1-oracle` | 02 Oracle | `p1-config`, `p1-layout-txn` | oracle repo: `contrib/sway-ipc-run` (adapter and `--candidate`, §5.2), `sway-ipc/adapters/bloodward.md` | 0 | 0 |

```sh
# p1-surfaces
tests/run-client.sh ./probe order
# p1-outputs-seat: prints HEADLESS-3, HEADLESS-2, HEADLESS-1
WLR_HEADLESS_OUTPUTS=3 tests/run-client.sh ./probe outputs
# p1-xdg-shell: one test per row of both tables in 01 §7.5
blood test -k xdg
# p1-wayland-gate: all six checks in 01 U7
blood build bloodward.main --asan -o build/bw-asan && tests/gate.sh build/bw-asan
# p1-tree-model: .Proved, at most 20,000 states; its mutants are caught
blood test -k tree_reparent
# p1-ipc: then 02's GET_VERSION smoke script
blood test --engine vm -k ipc_frame --fuzz 200
# p1-config
blood test --engine vm -k lexer --fuzz 200
# p1-layout-txn: 02's `one_window` geometry, then the barrier model
blood test -k title_geometry && blood test -k transaction
# p1-oracle: rung O1 (§5.2)
```

**Exit:** `empty` and `one_window` match Sway through an unmodified config.

### 3.3 Phase 2: tree, command and IPC parity

| Unit | Spec | After | Files | Prod | Other |
|---|---|---|---|---:|---:|
| `p2-tree-core` | 02 2A | `p1-oracle` | `src/tree/{focus,workspace,container}.blood`, `tests/verify/tree_focus_tests.blood` | 1,900 | 50 |
| `p2-tree-float` | 02 2A | `p2-tree-core` | `src/tree/{floating,scratchpad,fullscreen}.blood`, `tests/verify/tree_scratch_tests.blood` | 1,250 | 50 |
| `p2-tree-arrange` | 02 2A, 04 §4 | `p2-tree-float` | extend `src/tree/{arrange,transaction}.blood`, new `src/tree/output.blood`, `tests/verify/{tree_outputs,sim_loop}_tests.blood` | 800 | 180 |
| `p2-cmd-registry` | 02 2B | `p1-oracle` | `src/command/{dispatch,criteria}.blood`, `tests/verify/criteria_tests.blood`; `package.blood` (4) | 1,054 | 65 |
| `p2-cmd-tree` | 02 2B | `p2-tree-arrange`, `p2-cmd-registry` | `src/command/tree_ops.blood` | 1,150 | 0 |
| `p2-cmd-config` | 02 2B | `p2-cmd-registry` | `src/command/{settings,bindings}.blood`, extend `src/command/{config,session,lexer}.blood` | 1,400 | 0 |
| `p2-ipc-schema` | 02 2C | `p2-tree-arrange` | `src/ipc/schema.blood`, extend `src/ipc/replies.blood` | 1,050 | 0 |
| `p2-ipc-events` | 02 2C | `p2-ipc-schema`, `p2-cmd-tree`, `p2-cmd-config` | `src/ipc/events.blood`, extend `src/ipc/server.blood` | 800 | 0 |
| `p2-foreign-toplevel` | 03 #11 | `p2-cmd-tree` | `src/protocols/foreign_toplevel.blood` | 240 | 0 |
| `p2-gate` | 02 Oracle, 03 §4 | `p2-ipc-events`, `p2-foreign-toplevel` | `benches/core.blood`, extend `src/main.blood` with `--self-test-layout-1000` | 30 | 120 |

```sh
# p2-tree-core / p2-tree-float / p2-tree-arrange
blood test -k tree_focus
blood test -k tree_scratch
blood test -k tree_outputs && blood test --engine native -k sim_loop
# p2-cmd-registry: every row of the oracle's command-coverage.toml has evidence or a
# named deviation; criteria fuzz
blood test -k command_census && blood test --engine vm -k criteria --fuzz 200
# p2-cmd-tree, p2-cmd-config: native goldens, then rung O2's state corpus
blood test -k command
# p2-ipc-schema, p2-ipc-events: fixtures field by field, then rung O2's event corpus
blood test -k ipc
# p2-foreign-toplevel: oracle fixture requests reach the same tree mutations
# p2-gate: rung O2 in full, then the Phase 2 kernels: tree layout, criteria parse, tree JSON
blood bench benches/core.blood --samples 50
```

**Exit:** rung O2 passes: no crash, no harness error, no unexplained mismatch.

### 3.4 Phase 3: bare metal

| Unit | Spec | After | Files | Prod | Other |
|---|---|---|---|---:|---:|
| `p3-ffi` | 03 `p3-ffi-hw` | `p2-gate` | `src/ffi/{libseat,libdrm,gbm,egl,gles2,libinput,udev,display_info,cairo,xcursor}.blood` (866), extend `src/ffi/shim.c` (34), vendored `protocols/*.xml`, `tools/wlgen/generate.sh`, routes and stubs, `src/wayland/lock_gate.blood` (40), `package.blood` (20) | 960 | 0 |
| `p3-wayland-full` | new (§1) | `p3-ffi` | extend `src/wayland/{compositor,subcompositor,shm,seat,output,data_device}.blood`, new `src/wayland/{pointer,touch}.blood` | 900 | 0 |
| `p3-drm` | 03 `p3-seat-drm` | `p3-ffi` | `src/backend/{seat,drm,edid}.blood` (1,600), extend `src/main.blood` (150) | 1,750 | 0 |
| `p3-render` | 03 `p3-gles2-render` | `p3-drm`, `p3-wayland-full` | `src/render/{egl,gles2,dmabuf,shm_upload,damage,titlebar,cursor}.blood`, `benches/hw_perf.blood` | 1,900 | 40 |
| `p3-input` | 03 `p3-libinput` | `p3-render` | `src/backend/input.blood` (1,040), `src/protocols/cursor_shape.blood` (160) | 1,200 | 0 |
| `p3-seat-ops` | new (§1) | `p3-input` | `src/wayland/seat_ops.blood` | 1,000 | 0 |
| `p3-proto-shell` | 03 `p3-proto-shell-buf` | `p3-render` | `src/protocols/{layer_shell,xdg_output,xdg_decoration,kde_decoration,dmabuf,viewporter,fractional_scale,single_pixel}.blood` | 1,300 | 0 |
| `p3-proto-output` | 03 | `p3-render` | `src/protocols/{output_management,output_power,gamma_control,screencopy,presentation_time}.blood` | 1,160 | 0 |
| `p3-proto-desktop` | 03, 04 §1 | `p3-input` | `src/protocols/{session_lock,idle,primary_selection,data_control,activation,pointer_constraints,shortcuts_inhibit}.blood`, `tests/verify/session_lock_tests.blood` | 1,260 | 120 |
| `p3-gate` | 03 `p3-gates-perf` | `p3-seat-ops`, `p3-proto-shell`, `p3-proto-output`, `p3-proto-desktop` | `scripts/verify-gates.sh`, new `src/backend/outputs.blood` and `src/ipc/devices.blood`, and the hooks that the protocol units left for the event loop, the renderer, DRM and the input router | 0, and about 500 that the phase had left | 210 |

**Session lock.** The lock touches most of this phase, so its shared state lands first. `p3-ffi`
adds `src/wayland/lock_gate.blood` and one `LockGate` field in the server state:

- `phase`: `.Open`, `.Arming`, `.Locked` or `.Abandoned`. **Only `session_lock.blood`
  writes it**, and it sets `.Arming` and increments `lock_gen: u64` (monotonic, starting at 1)
  before doing anything else for an accepted `lock`, scheduling a repaint on every enabled output.
- `surfaces`: the lock surface for each output. Only `session_lock.blood` writes it.
- `presented_lock_gen`: one `Option<u64>` per output, recording the `lock_gen` of its last
  *presented* lock-only frame (`None` if the last presented frame was normal, or if cleared).
  Only `p3-render` writes it on flip completion, and only `p3-render` and `p3-drm` clear it to `None`.
- Two predicates: `allows_normal()` is true only when `.Open`; `accepts_focus(surface)` is
  true when `.Open` or when `surface` is a lock surface. `is_covered(out)` is true iff
  `presented_lock_gen[out] == Some(lock_gen)` (so a stale lock-only frame from a prior lock
  generation A, or an in-flight normal flip queued after A unlocked and before lock B was
  accepted, can never satisfy B's coverage).

Every other unit only reads. "Locked" below means any phase but `.Open`.

| Unit | While locked | Test |
|---|---|---|
| `p3-wayland-full` | The seat's one focus setter refuses a surface that fails `accepts_focus`. IPC focus, activation, layer shell and X11 all go through it. | `lock_focus` |
| `p3-drm` | Clears `presented_lock_gen` to `None` when an output is enabled or plugged in, and on `enable_seat`. | `lock_cover` |
| `p3-render` | Composes and submits lock-only frames: lock surface, black, or red when `.Abandoned`. Tags each submitted frame with `None` (normal) or `Some(lock_gen)` (lock-only), and updates `presented_lock_gen` when that flip *completes*—so neither a normal flip already in flight nor a prior lock generation's frame can satisfy a new lock. | `lock_render` |
| `p3-input` | Delivers keys, pointer and touch to lock surfaces only. Runs only `--locked` bindings. VT switching always works. | `lock_input` |
| `p3-seat-ops` | Cancels a drag or resize in progress and starts none. | `lock_ops` |
| `p3-proto-output` | Screencopy sends `failed`. It checks again at copy time, so a `copy_with_damage` that was already waiting fails too. | `lock_capture` |
| `p3-proto-desktop` | Owns every phase change. Increments `lock_gen` and schedules repaint on accept; sends `locked` only once every enabled output has `presented_lock_gen == Some(lock_gen)`; clears focus on accept; keeps the lock when its client dies. Model-check rapid unlock → in-flight normal flip → relock B in `pkg/verify`. | `session_lock` |
| `p3-gate` | Checks the units together, live (below). | `lock_` |

These tests build a `LockGate` value directly, so `p3-proto-output` and
`p3-proto-desktop` can run in parallel. `p3-ffi` adds no test of its own: a predicate that
only tests reach fails `blood lint`.

```sh
# p3-ffi
test "$(wc -l < src/ffi/shim.c)" -le 400 && tools/wlgen/generate.sh --check
# p3-wayland-full: truncating a mapped pool must not kill the compositor
blood test -k shm && blood test -k lock_focus
blood build bloodward.main --asan -o build/bw-asan && tests/gate.sh build/bw-asan
# p3-drm: pure EDID and CRTC matching, then a TTY boot with a VT switch and back
blood test -k edid && blood test -k crtc && blood test -k lock_cover
# p3-render: foot with titlebars on a TTY
blood test -k damage && blood test -k lock_render
blood bench benches/hw_perf.blood --samples 50      # bench_damage_ring_union
blood profile src/render/damage.blood --prove
# p3-input / p3-seat-ops / p3-proto-output
blood test -k lock_input
blood test -k lock_ops
blood test -k lock_capture
# p3-proto-desktop: the lock model is .Proved
blood test -k session_lock
# p3-gate
blood test -k lock_
scripts/verify-gates.sh
```

Live checks on a TTY, recorded in the unit's evidence:

| Unit | Clients |
|---|---|
| `p3-input`, `p3-seat-ops` | keyboard, pointer, `Ctrl+Alt+F1..F12`; drag and resize tiled and floating windows |
| `p3-proto-shell` | `waybar`, `wbg`, `foot` at a fractional scale |
| `p3-proto-output` | `wlr-randr`, `kanshi`, `wlopm`, `wlsunset`, `grim` |
| `p3-proto-desktop` | `swaylock` (also `kill -9` it: the screen stays locked and red), `swayidle`, `wl-copy`, `wl-paste` |
| `p3-gate` | under `swaylock`: `grim` fails, including a capture already waiting; keys reach no other client; `swaymsg` focus changes nothing; hotplug and a VT switch show no desktop frame |

`p3-gate` ran the last three rows in a QEMU guest with a virtio GPU, seatd and the ASan build,
not on a real GPU:

- `grim` and QEMU's own screenshot of the scanout are the same, pixel for pixel. Under `swaylock`, and
  after a `kill -9` of it, `grim` fails.
- While locked, the scanout is the lock client's one color, or `#990000` once it was killed. That holds
  across a VT switch, and across unplugging the connector and plugging it back in.
- `wlr-randr` sets modes, scale 1.5 and positions, and a mode that the monitor lacks fails. `wlopm`,
  `waybar`, key bindings, layout switching and presentation feedback work.

Still open, because that guest cannot show them: real AMD, Intel and NVIDIA GPUs (R9), gamma tables
(virtio has none) and a client that draws on the GPU. `output transform` does not turn the picture on
DRM, so `wlr-output-management` refuses it there.

**Exit:** a usable daily session on one GPU, rung O2 still passing, every gate in §5
passing.

### 3.5 Phase 4: native Xwayland (committed)

| Unit | Spec | After | Files | Prod | Other |
|---|---|---|---|---:|---:|
| `p4-xwl-core` | 03 `p4-xwayland-core` | `p3-gate` | `src/ffi/xcb.blood` (286), extend `src/ffi/shim.c` (14 + 3 from unused Phase 3 shim allowance), `src/xwayland/{server,shell}.blood` (800), `package.blood` (6), `flake.nix`, `tests/xwayland.py`, `tests/verify/xwl_pairing_tests.blood` (100), `benches/xwl.blood` (30) | 1,106 | 130 |
| `p4-xwm` | 03 `p4-xwayland-core` | `p4-xwl-core` | `src/xwayland/xwm.blood` (1,150), extend `src/tree/transaction.blood` with geometry readiness (50) and `tests/verify/transaction_tests.blood` with Xwayland views once they exist (20). Wires X11 views into the session, IPC, criteria, input, renderer and taskbars | 1,200 | 20 |
| `p4-xwl-props` | 03 `p4-xwayland-ipc-clip` | `p4-xwm` | `src/xwayland/{properties,selection}.blood` | 800 | 0 |
| `p4-i3-suite` | 03 §3.3 | `p4-xwl-props` | oracle repo: `contrib/i3-suite-run` (with `--candidate`), `i3/adapters/bloodward/`. Here: `tests/xwayland.py`, and fixes for what the suite and the comparison with Sway found | 93 | 122 |
| `p4-gate` | 03 §4 | `p4-i3-suite` | oracle repo: `pins.toml`, committed `bloodward` snapshots; full ladder and launch checklist (§7) | 0 | 0 |

```sh
# p4-xwl-core: pairing model, including unmap and destroy on either side, before and after
# pairing, and a buffered surface paired with a window that is not map-eligible
blood test -k xwl_pairing
blood bench benches/xwl.blood --samples 50          # bench_x11_serial_pair
blood build bloodward.main --release -o build/bloodward
python3 tests/xwayland.py build/bloodward            # headless lifecycle
# p4-xwm: xeyes and xterm map; X11 focus goes through the seat's focus setter; an override-redirect menu opens in place
blood test -k transaction                          # extend with Xwayland views in p4-xwm
python3 tests/xwayland.py build/bw-asan windows    # X11 clients in the tree: layout, focus, dialogs, menus, kill
python3 tests/xwayland.py build/bw-asan stalled    # an Xwayland that stops reading blocks nothing, and is replaced
# p4-xwl-props: window_properties match Sway; copy and paste both ways
# p4-i3-suite: rung O3 (§5.2), and the same X11 script against both compositors
python3 tests/xwayland.py build/bw-asan compat
WLR_BACKENDS=headless WLR_RENDERER=pixman python3 tests/xwayland.py "$SWAY" compat
# p4-gate
scripts/verify-gates.sh
```

**Exit:** rung O3 passes and the whole ladder passes on one commit.

### 3.6 Seeding `mu3`

The tables parse mechanically. From the repository root, this prints one command per
unit; review the output, then pipe it to `sh`:

```sh
mu3 ws init bloodward-impl --repo .
awk -F'|' 'NF == 8 && /^\| `p[0-4]-/ {
  gsub(/[` ]/, "", $2); gsub(/[` ]/, "", $4)
  printf "mu3 unit add --ws bloodward-impl %s \"%s: docs/PLAN.md section 3\"", $2, $2
  if ($4 != "none") { n = split($4, d, ","); for (i = 1; i <= n; i++) printf " --after %s", d[i] }
  print ""
}' docs/PLAN.md
```

Each brief should quote the unit's table row, its verify lines, the spec sections it
names, and [AGENTS.md](../AGENTS.md).

---

## 4. LOC ledger

### 4.1 What is counted

Physical lines (`wc -l`) of every tracked hand-written `.blood`, `.c`, `.h` and `.sh`
file, **including tests and tools**. Not counted: generated `src/wl/gen.blood`, vendored
protocol XML, Nix files, lock files and documentation.

```sh
count() { git ls-files -- "$@" | xargs -r cat | wc -l; }
count '*.blood' '*.c' '*.h' '*.sh' ':!src/wl/gen.blood'       # hard ceiling: 35000
wc -l < src/ffi/shim.c                                        # hard ceiling: 400
count 'src/wl/gen.blood'                                      # report only
```

`git ls-files` skips untracked files, so `git add` new ones first.

Generated code is reported separately. 01 measured **1,484** lines for `wayland.xml` and
`xdg-shell.xml`. The remaining protocols are not measured yet.

### 4.2 Production, by module

| Module | Built from | Cap | Limit in specs |
|---|---|---:|---:|
| `package.blood` and build stubs | `p0-build` 40 + later manifest entries 4 + 6 + 4 + 20 + 6 | 80 | 40, stub only |
| `src/main.blood` | 120 + 100 + 30 + 150 | 400 | 500 |
| `src/ffi/shim.c` | 352 + 31 + 17 (3 unused Phase 3 lines reassigned) | 400 | 400 |
| `src/ffi/*.blood` | queue 90 + pango 150 + hardware 866 + xcb 286 | 1,392 | 1,500 |
| `src/wl/rt.blood` | 80 | 80 | 80 |
| `src/wayland/` | 130 + 450 + 350 + lock gate 40 + 900 + 1,000 | 2,870 | 4,000 |
| `src/backend/` | headless 150 + DRM 1,600 + input 1,040 | 2,790 | 4,000 |
| `src/render/` | 1,900 | 1,900 | 2,000 |
| `src/protocols/` | 620 + 240 + 160 + 1,300 + 1,160 + 1,260 | 4,740 | 5,000 |
| `src/tree/` | 550 + 800 + 1,900 + 1,250 + 800 + 50 | 5,350 | 5,500 |
| `src/command/` | 250 + 650 + 1,050 + 1,150 + 1,400 | 4,500 | 4,500 |
| `src/ipc/` | 850 + 1,050 + 800 | 2,700 | 2,700 |
| `src/xwayland/` | 800 + 1,150 + 800 | 2,750 | 3,000 |
| `tools/wlgen/` | 350 | 350 | 350 |
| **Production total** | | **30,302** | |

`src/tree/` is 02's 5,500 minus its 200-line slot map, plus 50 lines for Xwayland
geometry waits. `src/protocols/` starts from 03's unit caps. Its per-module caps total 4,640;
40 of those moved to `src/wayland/` with the lock gate, which leaves 4,600 and 140 lines of
integration slack. The other 40 lines of slack pay for the later `package.blood` entries.

### 4.3 Everything, by phase

| Phase | Production | Harness | `pkg/verify` suite | Contract tests | Total | Cumulative |
|---|---:|---:|---:|---:|---:|---:|
| 0 | 1,162 | 120 | 0 | 50 | 1,332 | 1,332 |
| 1 | 4,930 | 100 | 415 | 500 | 5,945 | 7,277 |
| 2 | 9,674 | 120 | 345 | 800 | 10,939 | 18,216 |
| 3 | 11,430 | 250 | 120 | 450 | 12,250 | 30,466 |
| 4 | 3,106 | 30 | 120 | 200 | 3,456 | 33,922 |
| **Total** | **30,302** | **620** | **1,000** | **2,000** | **33,922** | |

**33,922 ≤ 35,000. Reserve: 1,078.**

- *Harness*: probe client, client runner, gate scripts, benchmarks.
- *`pkg/verify` suite*: 04's budget, split by where each driver first lands.

| Driver (04 §1) | LOC | Lands in |
|---|---:|---|
| Shared projections and glue | 90 | `p1-tree-model` |
| Tree graphs: reparent 90, focus 50, scratch 50, outputs 50 | 240 | `p1-tree-model`, `p2-tree-core`, `p2-tree-float`, `p2-tree-arrange` |
| IPC framer tape | 70 | `p1-ipc` |
| Lexer/parser tape | 85 | `p1-config` |
| Transaction barrier: xdg 80, Xwayland 20 | 100 | `p1-layout-txn`, `p4-xwm` |
| Simulated loop | 130 | `p2-tree-arrange` |
| Criteria tape | 65 | `p2-cmd-registry` |
| Session lock | 120 | `p3-proto-desktop` |
| Xwayland pairing | 100 | `p4-xwl-core` |
| **Total** | **1,000** | |

- *Contract tests*: `*_tests.blood` beside the code, for goldens, wire bytes and
  protocol errors. The specs left these uncapped. 2,000 is this plan's allowance, chosen
  so no hand-written category escapes the ceiling.

Production reaches 15,766 lines by the end of Phase 2, against 02's ~15,000 estimate. The
extra is charged to this ledger, as 02 requires.

### 4.4 Rules

- A cap is a ceiling, not a target.
- Over cap: simplify first. If that fails, take lines from the reserve in a commit that
  edits these tables. Record the phase's actual count at each phase gate. By §4.1, Phase 2 ended
  at 15,476 lines of its 18,216, and Phase 3 at 29,547 of its 30,466.
  The 215 lines of `p4-i3-suite` come out of what the other Phase 4 units left unused.
  Phase 4 takes 200 lines from the reserve for the bounded Xwayland lifecycle and
  surface pairing in `p4-xwl-core`. The X11 transaction model remains in `p4-xwm`,
  where X11 views and their geometry waits first exist.
- **Never delete a test to make room.** Cut scope.
- If the reserve drops below 500, stop and ask the maintainer what to cut. Candidates, in
  order: `kde-server-decoration`, the X11 clipboard bridge, the legacy (non-atomic) KMS
  path.
- DESIGN's "Deferred / Optional" protocols stay unplanned. Each needs reserve and a
  maintainer's decision.

---

## 5. Verification ladder

Cheapest first. Each rung assumes the ones above it pass.

### 5.1 Blood rungs

| Rung | Command | Passes when | From |
|---|---|---|---|
| **1. Incremental** | `blood check && blood test` | both exit 0 | always |
| **2. Full suite** | `BLOOD_NO_VERDICT_CACHE=1 blood test && blood lint` | exit 0, `cached` absent | landing |
| **3. Models** | `blood test -k NAME` for `tree_*`, `transaction`, `session_lock`, `xwl_pairing` | every graph is `.Proved` within 20,000 states, and each planted mutant is caught by its intended invariant | `p1-tree-model` |
| **4. Fuzz** | `blood test --engine vm -k NAME --fuzz 200` for `lexer`, `ipc_frame`, `criteria` | exit 0 | `p1-ipc` |
| **5. Static** | `blood profile bloodward.main --static`<br>`blood profile FILE --prove` | no `CHECKED Index` or `CHECKED BufGet` in the named inner kernels | `p2-gate` |
| **6. Allocation** | `blood profile bloodward.main --alloc --heap-live --no-checksum -- --self-test-layout-1000` | `HEAP LIVE` is 0 at exit; allocations do not grow with iterations | `p2-gate` |
| **7. Bench** | `blood bench --samples 50 --save NAME`, later `--compare NAME` | every 03 Gate 6 target whose phase has landed is met; `@budget` test wrappers do not trap | `p2-gate` |

How to read them:

- **Models.** The four are the transaction barrier, session lock, Xwayland pairing and
  container tree. The tree is four small graphs (04's bounds: 6,000, 512, 5,184 and
  6,400), not their product. `.Bounded` and `.Unknown` are failures; `.Sampled` is not a
  proof. Past 20,000 states, split the graph by feature.
- **Fuzz.** A counterexample is saved in Blood's per-checkout cache (`~/.cache/blood`), and
  the next `--fuzz` run there replays it first. If it still fails, that run searches
  nothing new. Another worktree or machine does not see it, so record the `bt1_` token in
  the unit's evidence and reproduce with `blood test --replay TOKEN`. Add
  `--db "$(mktemp -d)"` to force a fresh search, and say which kind of run you report.
- **`--prove` exits 0 even when checks remain**, so read the report. A kernel missing from
  it is not proved.
- **`--compare` exits 0 on `NOISE / INCONCLUSIVE`.** That is not a pass; re-run on a quiet
  machine. Baselines saved by name live in the ignored `.blood/`, so they belong to one
  machine.
- **`blood bench` refuses any `needs`.** Keep kernels pure, as
  `pub fn bench_*(mut b: std.perf.Bencher) -> u64`.
- **Benchmarks arrive with their kernels**, so no gate asks for one that does not exist:
  `benches/core.blood` from `p2-gate`, `benches/hw_perf.blood` from `p3-render`,
  `benches/xwl.blood` from `p4-xwl-core`. Plain `blood bench` runs all that have landed.
  `-k` may be given only once, so select by file. `--compare` passes a benchmark that has no
  baseline, so save a new baseline in the unit that adds one.

### 5.2 Oracle rungs

Commit first, then set up once per shell. The runner rejects binaries from a dirty tree.

```sh
export BW="$PWD/build/bloodward" BW_SHA="$(git rev-parse HEAD)"
export SWAY="$HOME/hacking/sway/build/sway/sway"
export OUT="$(mktemp -d)"
mkdir -p build && blood build bloodward.main --release --opt 3 --lto thin -o "$BW"
cd "$HOME/hacking/swayward-wm/oracle"
export FONTCONFIG_FILE="$(nix develop --command printenv FONTCONFIG_FILE)"
run() {
  ./contrib/sway-ipc-run "$1" --compositor bloodward --binary "$BW" --candidate "$BW_SHA" "${@:2}"
}
```

`SWAY` must be a clean build of the commit in the oracle's `pins.toml`.

**Candidate pins.** `require_clean_binary` refuses a binary whose checkout is not at
`PINS[compositor]`, and `bloodward`'s commit changes with every unit. `p1-oracle` therefore
adds `--candidate SHA` to `sway-ipc-run`, and `p4-i3-suite` adds it to `i3-suite-run`:

- It sets `PINS["bloodward"]` to `SHA` for that process only. `pins.toml` is not written, and
  the flag can change no other pin: the Sway 1.12 baseline stays fixed.
- `SHA` must be a full 40-digit commit. The existing checks still run against it, so the
  checkout must be at `SHA` and clean, and results record `SHA` as their commit.
- It requires `--out`, so a candidate run never overwrites a committed snapshot.
- The started-build check normally reads a commit from `GET_VERSION`. The Blood
  0.0.30 guides show no way to stamp one into a build, so the `bloodward` adapter instead
  hashes the binary once, then again at each start, and fails if it changed.

Until `p4-gate` commits a real `bloodward` pin and snapshot, a run without `--candidate`
fails with a message saying so.

```sh
# O1 (Phase 1)
run scenarios --scenario empty --scenario one_window --out "$OUT/o1.toml"

# O2 (Phase 2, then every later phase gate): the Wayland corpora
run scenarios --corpus state --out "$OUT/state.toml"
run scenarios --corpus events --out "$OUT/events.toml"
run i3-derived --out "$OUT/i3-derived.toml"
run random --generator v1 --out "$OUT/random-v1.toml"
run random --generator v2 --out "$OUT/random-v2.toml"
run command-fuzz --budget local --out "$OUT/command-fuzz.toml"
run wire-fuzz --budget local --out "$OUT/wire-fuzz.toml"
./contrib/sway-ipc-run differential --a sway --a-binary "$SWAY" --b bloodward --b-binary "$BW" \
  --candidate "$BW_SHA" --generator v3 --seed 0 --seeds 32 --steps 40 --out "$OUT/random-v3.toml"

# O3 (Phase 4): i3's 242 X11 test files, serial, inside the oracle container.
# Run twice; the two results must agree. /tmp would not do for the checkout: each test has its own.
podman run --rm --memory 4g --memory-swap 4g --security-opt label=disable \
  -v "$PWD:/oracle" -v "$BW_CHECKOUT:/bw:ro" -v /nix/store:/nix/store:ro -v "$OUT:/out" sway-ipc-oracle \
  sh -c 'git config --system --add safe.directory /bw; ./contrib/i3-suite-run --compositor bloodward \
    --binary /bw/build/bloodward --candidate "$(git -C /bw rev-parse HEAD)" --parallel 1 --shard 1/1 \
    --out /out/i3.toml --work-dir /out/i3-work'
```

- **O1 and O2 pass** with a nonzero row count per corpus, no crash, no harness error, and
  no unexplained mismatch. Exit 0 alone proves nothing. Approved deviations are listed
  separately; the first is 02's valid-JSON reply to invalid UTF-8.
- **O3 passes** when every stable assertion that passes in `i3/results/sway-1.12.toml`
  passes here. That is the target because Sway does not pass everything: its committed
  result has 1,641 passes, 667 failures, 20 skips and 1,401 unreached.

**Approved deviations, with the rows each one costs.** Anything else that mismatches is a bug.

| Deviation | Rows | Until |
|---|---|---|
| The focus never stays on a window that the scratchpad hides. Sway leaves it there when a child of the group is fullscreen, and then cannot switch workspaces | state 5 | kept |
| A closed window does not hold up the transaction for 200 ms (02, 04 §1) | random-v1 1, random-v2 1 | kept |
| A half-closed or oversized IPC stream is disconnected, and a reply to invalid UTF-8 is valid JSON (02) | wire-fuzz 4 | kept |
| `include` runs no command substitution (02). Fedora's stock Sway config has an `include '$(...)'`, which is reported and skipped | i3 `313-include.t` 10 | kept |

One more state row mismatches, `floating_split_on_fresh_workspace_representation`: the fixture was
recorded with another `foot`. The pinned Sway fails it here too, with the same box as `bloodward`.

Not counted are rows that change from run to run: a transaction that waits for `foot` ends after
200 ms, and the oracle reads the tree after 150 ms.

**Bugs of Sway and wlroots that `bloodward` does not copy.** When Sway is clearly wrong, do what is right
and add a line here. `tests/xwayland.py compat` runs against both and marks with `SWAY` what differs. None
of these costs a row.

| Sway 1.12 | `bloodward` | Seen in |
|---|---|---|
| A floating client that still answers an older configure undoes a `resize` that came since, for good | A size counts as the client's wish only if it answers the last one that it was given | `floating_toggle_ppt_resize`: Sway fails 3 runs in 40, `bloodward` failed 13 and now none |
| `focus parent` gives the X11 focus and `_NET_ACTIVE_WINDOW` to the last window of the group, which gets no keys | Nobody has the X11 focus then, as in i3 | `compat` |
| A `WM_WINDOW_ROLE` set before the map is not read, so `for_window` and `assign` by `window_role` miss | Read with the other properties | `compat` |
| `_NET_WM_STATE` may be written over before it is read, so a modal dialog may tile | Read first | `compat` |
| About 1 X11 map in 25 is lost when the buffer comes before the association (R4) | Mapped once all is there | `compat`, and the re-map lines of the i3 suite |
| `_NET_WM_MOVERESIZE` with no button down starts a drag that nothing ends | Refused, as is one for a window that was not pressed, or with another button | `compat`, `xwm` tests |
| `_NET_WM_MOVERESIZE_CANCEL` does nothing | Ends the drag of that window | `xwm` and `seat_ops` tests |
| A press on a lock surface can start a drag once the session is unlocked | A press from before or under a lock drags nothing after it | `lock_ops` tests |
| `allow_tearing toggle` always denies, and `output ... allow_tearing toggle` always allows | Both toggle. With no such output, as in a config, the latter allows | `command/` tests |
| `-C` accepts a config that ends inside a block, and an `include` that is not UTF-8 | Refused | `config validation` |

By choice, not for a bug: `_NET_WM_PID` counts before what XRes says (03 §3.4), and
`_NET_WM_STATE_DEMANDS_ATTENTION` makes a window urgent, which Sway leaves out. With `output ... allow_tearing
yes`, a fullscreen window that no `allow_tearing` command spoke for tears while it is scanned out directly. Sway
waits for its client to ask through `tearing-control-v1`, which is deferred here.

**Known gaps,** which no corpus sees:

- Sway opens a window on the workspace from which `exec` started it. Here `exec foot; workspace 2` opens it on 2.
- No drag and drop between X11 and Wayland clients (Xdnd), and an X11 client cannot iconify itself (`WM_CHANGE_STATE`).

Run the oracle inside this repository's `nix develop`. Without `pkg-config`, the runner reports the 230
rows of its own fixture client as `not applicable`, and still looks fine.

| Corpus | Phase 3, before `p3-gate` (match / mismatch) | Phase 3 | `p4-i3-suite` |
|---|---:|---:|---:|
| state | 4,936 / 51 | 4,980 / 6, and 1 unstable | 4,981 / 6 |
| events | 45 / 0 | 45 / 0 | 45 / 0 |
| i3-derived | 4,160 / 0 | 4,160 / 0 | 4,160 / 0 |
| random-v1 | 499 / 1 | 499 / 1 | 499 / 1 |
| random-v2 | 868 / 132 | 999 / 1 | 999 / 1 |
| random-v3 | 20 / 12 | 32 / 0 | 32 / 0 |
| command-fuzz | 449 / 0 | 449 / 0 | 449 / 0 |
| wire-fuzz | 12 / 4 | 12 / 4 | 12 / 4 |

| O3: i3's 242 files | pass | fail | skip | unreached | Stable passes of Sway that are missing |
|---|---:|---:|---:|---:|---:|
| Sway 1.12, as committed | 1,641 | 667 | 20 | 1,401 | |
| `bloodward`, before `p4-i3-suite` | 1,651 | 628 | 20 | 1,456 | 16 of 1,517 |
| `bloodward`, `p4-i3-suite` | 1,666 | 665 | 20 | 1,404 | 1 of 1,517: the `include` above |

The first 128 files ran twice, serially, and agree. The other 114 ran once, in four shards, so
`p4-gate` still owes O3 its two full serial runs. No window needed the adapter's re-map.

`p3-gate` cleared the rows that the missing `xdg-decoration` had cost, and `p3-drm` those of
`create_output`.

`--compositor bloodward` works only after `p1-oracle` (`sway-ipc-run`) and `p4-i3-suite`
(`i3-suite-run`).

### 5.3 Runtime gates

`scripts/verify-gates.sh` runs these from `p3-gate` on. Measure release builds.

**Size:** stripped `--opt 3 --lto thin` at most 4.0 MiB; `--opt s --lto thin` at most
3.0 MiB. Explain any unit that adds more than 250 KiB.

**Memory:** `Private_Dirty` is the primary gate, because shared Mesa and Pango mappings
dominate `VmRSS`.

```sh
grep -E '^(Pss|Private_Dirty):' "/proc/$PID/smaps_rollup"
grep -E '^(VmRSS|VmHWM):' "/proc/$PID/status"
```

| Scenario | `Private_Dirty` | `VmRSS` |
|---|---:|---:|
| Headless, idle | 6 MiB | 28 MiB |
| Headless, 50 windows and 100 IPC queries | 12 MiB | 35 MiB |
| DRM, idle, one output | 16 MiB | 48 MiB |
| DRM, 50 windows with titlebars | 35 MiB | 70 MiB |
| 200 windows opened and closed | ≤1% drift | ≤1% drift |

**Idle:** no poll call may *start* during a 10-second window after startup settles. Launch
under `strace -ttt`; `-c` would count startup calls. 03 Gate 4 has the script. It also fails
when the compositor never starts, dies, never polls, or uses CPU during the window.
`tests/gate.sh` has a lighter check without ptrace: `voluntary_ctxt_switches` unchanged
over 3 seconds.

**Frame time:** at most 1.0 ms p99 of compositor CPU on a 10-window workspace.

Measured at the Phase 3 gate, on x86_64:

| What | Measured | Limit |
|---|---:|---:|
| Stripped, `--opt 3` / `--opt s` | 2.70 / 2.05 MiB | 4.0 / 3.0 MiB |
| Headless, idle: `Private_Dirty` / `VmRSS` | 5.5 / 20.5 MiB | 6 / 28 MiB |
| Headless, 50 windows and 100 queries | 6.4 / 21.3 MiB | 12 / 35 MiB |
| Drift after 200 more windows | 0.4% / 0.1% | 1% |
| Poll calls and CPU ticks in 10 idle seconds | 0 / 0 | 0 / 0 |
| `bench_damage_ring_union` | 0.29 µs | 1 µs |
| `bench_tree_layout_50` | 4.5 µs | 15 µs |
| `bench_cmd_parse_criteria` | 4.0 µs | 5 µs |
| `bench_ipc_get_tree_json` | 78.6 µs | 80 µs |

Not measured: both DRM rows of the memory table, and the frame time. They need a real GPU.
`bench_ipc_get_tree_json` has no room left, and one run in four went over.

---

## 6. Risk register

| # | Risk | Hits | Mitigation | Trigger to act |
|---|---|---|---|---|
| R1 | **LOC ceiling.** The reserve is 3.1%. The caps for `p3-wayland-full`, `p3-seat-ops` and contract tests (3,900 lines) are this plan's estimates, not a spec's | P3, P4 | Record actuals at each phase gate; §4.4 rules | Reserve below 500 |
| R2 | **`shim.c` headroom.** The prototype is 352 lines. 48 remain for libseat, libinput, page-flip and Xwayland callbacks | `p3-ffi` | Write all Phase 3 and 4 trampolines first, before the bindings. Anything that is not a callback is imported directly by Blood | Over 386 lines after `p3-ffi` |
| R3 | **Pre-alpha Blood.** A release can change syntax, `std` or the FFI | all | One pin, upgrades in their own commits, C ABI confined to `src/ffi/` and `src/wl/` | An upgrade needs more than mechanical edits |
| R4 | **Xwayland pairing races.** X11 and Wayland sockets have no mutual ordering. Pinned wlroots itself loses maps when the first buffer arrives before the pairing (oracle `i3/adapters/sway/README.md`) | `p4-xwl-core` | Model first. On pairing, map a surface that already has a buffer if its window is map-eligible. Clear pending entries and associations on X11 unmap, X11 destroy and `wl_surface` destroy (03 §3.2) | Any X11 window that never appears |
| R5 | **Session lock leak.** Showing the desktop once defeats the lock | every unit in §3.4's lock table | One shared `LockGate`. Model first, then live `kill -9`, hotplug and VT-switch tests. The model does not prove KMS scanout | Any unlocked frame |
| R6 | **Untrusted shm pools.** A client can truncate a mapped pool and raise `SIGBUS` | `p3-wayland-full` | Proposed, not prototyped: map only pools sealed with `F_SEAL_SHRINK`, and `pread` the rest | Unsealed clients miss the 1.0 ms frame budget |
| R7 | **Transaction timing.** Small ordering errors show up as flaky oracle results | `p1-layout-txn` on | Barrier model, simulated clock, 200 ms timeout, no sleeps in tests | A scenario that passes only on retry |
| R8 | **`pkg/regex` is not PCRE2.** Some Sway criteria may not compile | `p2-cmd-registry` | Report invalid criteria; never return "no match". List the unsupported syntax | A real config fails to load |
| R9 | **GPU and driver variance.** Modifiers, atomic support and buffer age differ | `p3-drm`, `p3-render` | One GPU, primary plane only, software cursor. Test AMD, Intel and NVIDIA before launch | A driver needs its own code path |
| R10 | **Model drift.** A proved model that no longer matches the code proves nothing | P2 on | Refine or replay each model against the production reducer (04 §1); keep the mutants | A bug a model should have caught |
| R11 | **aarch64 is untested.** All evidence so far is x86_64 | all | Little-endian assumptions are confined to `frame.blood` and the slot encoding. Build and run the headless gate on aarch64 before claiming support | Before launch |

---

## 7. Launch checklist

- [ ] §5 passes in full on one commit, and the ledger shows actual counts.
- [ ] The oracle has a committed `bloodward` snapshot, with every deviation classified.
- [ ] A full day's session on bare metal, including suspend, hotplug and lock.
- [ ] README and DESIGN §0 state the real LOC, size and memory figures in place of the caps.
- [ ] aarch64 is tested, or the README says it is not.
- [ ] The maintainer declares `bloodward` official.

> **Then update the organisation profile.** In `swayward-wm/.github` (checked out at
> `~/hacking/swayward-wm/org`), edit `profile/README.md`. It currently introduces
> `swayward` alone. Present both tracks, measured by the same oracle: **`swayward`**, the
> maximalist (animations, portals, accessibility, KDL), and **`bloodward`**, the compact
> one (native Sway config, at most 35k lines). Add `bloodward` to its repository table.

## 8. Not planned

- **Launching a bar for `bar {}`.** 02 covers parsing and `GET_BAR_CONFIG` only. Until
  someone specifies it, start `waybar` with `exec`.
