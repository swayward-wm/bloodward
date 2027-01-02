# bloodward: agent conventions

**Compact, formally verified, drop-in Sway 1.12 replacement written in Blood**

- [docs/PLAN.md](docs/PLAN.md): unit DAG, file ownership, LOC caps, gates. **Start here.**
- [docs/DESIGN.md](docs/DESIGN.md): principles and protocol scope.
- [docs/specs/](docs/specs/): how each part works.

## What this project is

The `swayward-wm` organisation has two tracks, measured by the same `sway-ipc-oracle`:

- **`swayward`** is the maximalist: a niri fork in Rust with animations, portals,
  accessibility and KDL.
- **`bloodward`** is the compact track: native Sway config and IPC, small enough for
  one person to read.

Hard limits:

- **35,000 hand-written lines**, tests and tools included. Count with PLAN §4.1. Stay
  within your unit's cap. Never delete a test to make room.
- **400 lines in `src/ffi/shim.c`**, with no WM logic in C.
- **Nothing outside Sway 1.12.** No wlroots, no Smithay, no third-party packages. Only
  `std` and first-party `regex`, `verify` (tests only) and `xml` (`tools/wlgen` only).

When full Sway breadth and size conflict, cut scope and document the cut.

## Git

- **Linear history only.** Rebase and squash onto `main`. **Never create a merge
  commit**, including when landing another agent's work.
- One unit is one commit. Match the log's style: `docs(spec): ...`, `chore(blood): ...`.
- Rebase first, then run the landing gate on the rebased commit.
- Never hand-merge `src/wl/gen.blood`. Regenerate it with `tools/wlgen/generate.sh`.

## Environment

Use `direnv allow` or `nix develop`. It supplies Blood `0.0.30`, `clang`, `lld` and every
system library.

- **Never set `LD_LIBRARY_PATH` globally.** It breaks unrelated programs.
- If a binary links but fails with `cannot open shared object file`, the dev shell lacks
  the rpath from [01 §2.2](docs/specs/01-ffi-wayland.md). Fix `NIX_CFLAGS_LINK` in
  `flake.nix`. Blood's own `ld_flags` accepts `-rpath` only for system directories.
- Put build output in `build/`. It is ignored, as is `.blood/`.

## Gates

```sh
blood check && blood test                     # while working
BLOOD_NO_VERDICT_CACHE=1 blood test           # before landing: full, uncached
blood lint                                    # before landing
```

- Trust the defaults while working. Checking is incremental per function, and `blood test`
  re-runs only tests whose dependencies changed.
- `blood lint` fails on public code that only tests reach (`unwired_export`). Wire it in
  or delete it. PLAN §2 names the four early units that are exempt.
- PLAN §5 has the model, fuzz, profile, bench, memory, idle and oracle gates.
- Report only commands you ran, with their results. Say what you did not run.

## Blood 0.0.30

Blood is pre-alpha and may postdate your training. Look things up; do not guess.

```sh
blood guide language            # also: std, ffi, testing, perf, ownership, effects
blood map --sig 'std.sys.Unix*'
blood show --docs std.SlotMap
```

**Use these:**

| Need | Use |
|---|---|
| Names from elsewhere | The full path. **There are no imports.** |
| Nodes that refer to each other | `std.SlotMap<T>` and `SlotMap.Key<T>` |
| File descriptors | `std.os.Fd`, which is linear: consume it exactly once |
| Command line | `@derive(cli.Command)` |
| JSON with a fixed shape | `@derive(std.Json)`; use `std.json.Writer` for tree nodes |
| Event loop | `std.sys.Poll`, `std.sys.TimerHeap`, `std.sys.Signals` |
| Sockets and children | `std.sys.Unix`, `std.sys.Process`, `std.sys.spawn_io` |
| The 14-byte `i3-ipc` header | `std.bytes.Reader`: `take(6)`, then `u32_le()` twice |
| Scratch memory | `service std.mem.Arena`, at FFI and string boundaries |
| Temp dirs and test fakes | `std.r#test` in source; query it as `std.test` in `blood map` |

**Avoid these:**

- **Do not use `bind.Pack` for `i3-ipc`.** It writes variable-length integers.
- `SlotMap.remove` swaps the last value into the gap. Keep any order that users can see in
  an explicit list of keys.
- Two `SlotMap`s of the same `T` hand out equal keys. Give each node kind its own type.
- A test may not share a name with a function in its namespace. `test "area"` beside
  `fn area` is a `duplicate_definition`.
- `blood bench` refuses a benchmark that declares `needs`. Write kernels as pure functions.
- `@c_fn` exports may need only `extern service`s. They append to the queue and return.
  Never call the shim inside a `std.hot.with_box*` closure on that queue.
- No `-Werror` in the package's `c_flags`; it makes `blood test` refuse every test.
- `std.sys.Signal` has no `SIGCHLD`. Reap children as 02 describes.
- `blood profile --prove` exits 0 even with unproved checks. Read its report.

## Safety pillars

Details: [04](docs/specs/04-blood-pillars.md).

- **Models** (`pkg/verify`, in `tests/verify/`). If you change the transaction barrier,
  session lock, Xwayland pairing or tree structure, update the model first. Accept only
  `.Proved`, within 20,000 states. Keep the planted mutants failing.
- **Linear handles.** Every fd, `EGLImage`, page flip, transaction and resource has one
  owner and one release. Use `defer` for scoped owners and `errdefer` for rollback.
- **Bounds and budgets.** Inner damage and tree-walk loops must show no `CHECKED Index`
  under `--prove`. Put `@budget(max_heap_allocs: 0, max_buffer_copies: 0)` on a private
  test wrapper, never on the kernel: it traps at run time and blocks inlining.
- **Fuzz.** `blood test --engine vm -k NAME --fuzz 200`. A saved failure is replayed first,
  so a repeat run may search nothing new; `--db "$(mktemp -d)"` forces a fresh search.
  Record the `bt1_` token and reproduce with `--replay TOKEN`.

## References

Check behaviour against source before writing it. Do not port any one of them blindly.

| Source | Path | Use it for |
|---|---|---|
| `sway` | `~/hacking/sway` | What the behaviour must be |
| `wlroots` | `~/hacking/wlroots` | Protocol and hardware edge cases |
| `owl` | `~/hacking/oxwc/lib/owl` | How small it can be |
| `swayward` | `~/hacking/swayward-wm/swayward` | Cases the oracle already exposed |
| oracle | `~/hacking/swayward-wm/oracle` | The contract: fixtures and scenarios |

The local `sway` and `wlroots` checkouts are not at the oracle's pinned commits. Settle
disputes at the commits in the oracle's `pins.toml`.

Mark non-obvious behaviour with its source, as `path:symbol`:

```blood
// ref: sway/tree/container.c:container_detach
// ref: wlroots/xwayland/xwm.c:xwm_handle_unmap_notify
// ref: owl/src/render.c:owl_render_frame
// ref: swayward/src/layout/tiling_tree/movement.rs:move_in_direction
```

## Upgrading Blood

An upgrade is its own commit, `chore(blood): upgrade 0.0.X -> 0.0.Y`, with no feature work.
Read `blood guide upgrading` first.

1. Start from a clean tree.
2. In `flake.nix`, set `bloodVersion` and both SHA256s from the release's
   `SHA256SUMS.txt`. Leave `toolchain:` in `package.blood` alone: step 5 reads the old
   version from it.
3. Read the release's `UPGRADE.md` and `api-diff.txt`.
4. Enter the new shell and run `BLOOD_TOOLCHAIN=local blood pkg update`. The variable stops
   the old pin from selecting the old compiler.
5. Run `BLOOD_TOOLCHAIN=local blood rewrite --to <VERSION> --apply --allow-dirty`. It
   refuses a dirty tree without that flag, and steps 2 and 4 made the tree dirty. Review
   the diff.
6. Repeat steps 4 and 5 in `tools/wlgen`, which has its own lock file. Then run
   `tools/wlgen/generate.sh` and review what changed in `src/wl/gen.blood`.
7. Run the landing gate and oracle rung O1, then commit.
