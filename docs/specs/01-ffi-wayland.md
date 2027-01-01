# 01: FFI and Wayland Boundary (Phase 0–1)

Scope: everything between `libwayland-server`/`libxkbcommon` and bloodward's pure
Blood state: the C shim, the event queue, the poll loop, `tools/wlgen`, the
headless backend, and the globals real clients need. The i3 tree, IPC, config and
Pango metrics are out of scope.

**Status: prototyped.** The code here was compiled and run on Blood `0.0.30`,
wayland `1.26.0`, libxkbcommon `1.13.2` and wayland-protocols `1.50`. `foot` 1.29.0
and the oracle's `xdg-toplevel-fixture` both map windows against it. §9 lists what
was run; §10 lists what was not. Appendices A–C are verbatim prototype source.

`// ref:` paths are relative to `~/hacking`. In DESIGN.md shorthand, `owl/` is
`oxwc/lib/owl/` and `oracle/` is `swayward-wm/oracle/`.

---

## 1. Corrections to `docs/DESIGN.md`

Each row was tested. DESIGN.md should be amended; this spec follows the right column.

| DESIGN.md says | Actual behaviour |
|---|---|
| Blood cannot import variadic C functions | It can: `fn err(code: i32, fmt: std.ffi.CStr, ...arg: std.ffi.CStr) = "va_err"` works. `bw_error` still exists, but for handle lookup and hang-up (§3.3). |
| Blood has no `std.slot_map`; write ~200 LOC in-tree | `std.SlotMap<T>` ships: generational `SlotMap.Key<T>`, O(1), dense values. Drop the in-tree one. |
| `@c_fn` pointers cannot be passed to C | Confirmed: refused as `unsupported closure`. The shim calls Blood's exported symbol by name instead. |
| Callbacks "only enqueue raw events" | Not sufficient. `new_id` resources must be created inside the callback, and `wl_display.sync` must be queued too (§3.1, §3.2). |
| `foot` aborts without a keymap | `foot` 1.29.0 still maps without one. Send the keymap anyway: Sway does, and key input needs it. |
| Phase 1 globals omit `wl_subcompositor` and `wl_data_device_manager` | `foot` exits 230 without either one (§7.1). |

---

## 2. Package and linking

### 2.1 `package.blood`

```blood
Package {
    name: "bloodward"
    toolchain: "0.0.30"
    entry: "bloodward.main"
    ffi: Ffi {
        symbols: ["bw_*", "xkb_*", "free", "memfd_create"]
        linux: Link {
            c_sources: ["src/ffi/shim.c"]
            c_flags: ["-std=c11", "-Wall", "-Wextra"]
            libs: ["wayland-server", "xkbcommon"]
        }
    }
}
```

- `symbols` is the import allowlist: exact names or a trailing `*`.
- `libs` are bare `-l` names. The Nix clang wrapper supplies `-I` and `-L`, so
  `include_dirs` and `lib_dirs` stay empty.
- `toolchain` is root-only. If a `workspace.blood` is ever added, it must move there;
  Blood rejects it in a member package.
- Do not put `-Werror` in `c_flags`. `blood test` compiles C at `-O0`, where Nix's
  `_FORTIFY_SOURCE` emits a warning, and every test is then refused. Gate warnings
  separately (§8, U1).

### 2.2 `flake.nix` change (required)

Without an rpath the program links, then fails to start: `libwayland-server.so.0:
cannot open shared object file`. Blood's `ld_flags` accepts `-rpath` only for system
directories, so set it in `mkShell`, next to `shellHook`:

```nix
NIX_CFLAGS_LINK = "-Wl,-rpath,${pkgs.lib.makeLibraryPath (runtimeDeps pkgs)}";
```

---

## 3. C shim: `src/ffi/shim.c`

Full source: Appendix A, 352 lines. **Hard cap: 400.** It contains no
protocol names beyond `wl_display` and `wl_callback`, and no WM logic.

| Section | Lines (approx.) | API |
|---|---|---|
| Handles | 65 | internal `res_get`, `res_new`, `on_res_destroy` |
| Request dispatcher | 65 | internal `dispatch` (`wl_dispatcher_func_t`), `close_args_fds` |
| Bind, sync, client hooks | 50 | internal |
| Display | 60 | `bw_open`, `bw_socket`, `bw_dispatch`, `bw_flush`, `bw_serial`, `bw_close`, `bw_global`, `bw_global_remove` |
| Events to clients | 65 | `bw_post`, `bw_error`, `bw_destroy`, `bw_create`, `bw_version` |
| Interface tables | 20 | `bw_proto`, `bw_iface`, `bw_msg` |

Includes and shared state take the rest. Later libraries (libinput, libseat, DRM)
should be imported directly by Blood and use the shim only for callbacks.

### 3.1 What must happen inside the callback

libwayland dispatches every message from one socket read before returning.

- **`new_id` arguments.** `create_surface(id 5)` is often followed in the same read by
  `attach` on object 5. If 5 does not exist yet, libwayland kills the client. The
  dispatcher therefore creates the resource at once, generically, from
  `wl_message.types[n]`, with version `min(parent, interface)`.
- **Strings and arrays.** They point into libwayland's buffer, so they are copied.
- **Fds.** Ownership moves to the queue. Whoever consumes *or skips* the event closes
  them; `wl.close_fds` (generated) covers skipped and malformed requests. If the
  dispatcher rejects a request before queueing it, `close_args_fds` closes them:
  libwayland forgets every fd argument once a dispatcher returns. It walks the whole
  signature, because the fd can follow the failing argument (`create_pool` is `nhi`).
  `// ref: wayland/src/connection.c:wl_closure_dispatch`

### 3.2 `wl_display.sync` must be queued

libwayland answers `sync` itself, during dispatch. With deferred handling, `done`
then overtakes the events Blood has not sent yet. Measured with a client that binds
`wl_shm` and then syncs:

| | last `wl_shm.format` | `sync` done |
|---|---|---|
| Plain deferral | 2 | **0** (inverted) |
| With interposition | 1 | 2 |

`on_client` replaces the client's `wl_display` implementation. `get_registry`
forwards to the original; `sync` creates the callback and queues `EV_SYNC`. Reading
the original needs the public but deprecated `struct wl_resource`, which is why the
shim includes `wayland-server.h` rather than `wayland-server-core.h`. Both vtables
use the real `struct wl_display_interface` from that header, the type libwayland itself
declares. `// ref: wayland/src/wayland-server.c:display_interface`

### 3.3 Handles and errors

- Blood never sees a `wl_resource *`. It holds a `u64`: `generation << 32 | slot`.
  Every shim call on a stale handle is a no-op, so a client that vanishes mid-batch
  is harmless.
- `EV_GONE` fires for every destroyed resource, by request or by disconnect. It is the
  only place Blood drops per-object state.
- `bw_error` posts the error, flushes, **and destroys the client**. Our
  errors are posted outside dispatch, and in testing that alone left a silent client
  connected indefinitely.
- After `bw_error`, Blood adds the client to a `dead` set and skips its remaining
  queued requests (closing their fds) until `EV_CLIENT_GONE`.

### 3.4 `wl_list` and `wl_signal`

These are inline, so they stay in C. The shim uses `wl_list` for its global records
and `wl_listener` for client-created and client-destroyed hooks. Neither is exported
to Blood: `EV_GONE` replaces destroy signals, and Blood collections replace lists.

---

## 4. Event queue: `src/ffi/queue.blood`

Full source: Appendix B. The boundary function:

```blood
/// Called by src/ffi/shim.c from inside `bw_dispatch`, `bw_destroy` and `bw_close`.
@c_fn("bw_on_event")
pub fn on_event(q: u64, kind: u32, iface: u32, op: u32, client: u64, target: u64, args: [u64], bytes: [u8]) {
    std.hot.with_box_mut<Batch, ()>(q) { (mut b: Batch) -> () => b.push(kind, iface, op, client, target, args, bytes) }
}
```

`@c_fn` takes slices as `(ptr, size_t)` and may need only `extern service`s, so it
appends and returns.

**It is a pair of swapped buffers, not a fixed ring.** A ring would need a policy for
overflow, and dropping a request desynchronises the protocol. `Batch` holds three
growable vectors (events, argument slots, payload bytes) that keep their capacity, so
a warm loop should not reallocate.

`queue_swap` uses `std.hot.box_take` and `box_put` to exchange the full batch for the
drained one. This also makes reentrancy safe: `bw_destroy` and `bw_error`
synchronously call `bw_on_event`, which lands in the *other* batch.

> **Rule:** never call a `Shim` function inside a `std.hot.with_box*` closure on the
> queue. The box would be busy and `on_event` would trap.

| Kind | `target` | `args` |
|---|---|---|
| `EV_REQUEST` | object | one slot per wire argument |
| `EV_BIND` | new resource | `[token, version]` |
| `EV_SYNC` | new `wl_callback` | none |
| `EV_GONE` | dead handle (identity only) | none |
| `EV_CLIENT`, `EV_CLIENT_GONE` | 0 | none |

Slot encoding, the same in both directions:

| Wire type | `u64` slot |
|---|---|
| `i`, `f`, `h` | sign-extended; `f` stays raw 24.8 |
| `u` | zero-extended |
| `o`, `n` | handle; 0 is null |
| `s`, `a` | `offset << 32 \| length` into `bytes`; `u64` max is null. Events need a NUL after each string. |

`client` is an opaque key. It can be reused after `EV_CLIENT_GONE`, never before.

---

## 5. Main loop

One thread, one `std.sys.Poller`. libwayland's epoll fd is just another descriptor.

```blood
while running {
    loop {
        batch = ffi.queue_swap(q, move batch)
        if batch.events.is_empty() {
            flush_configures(mut s)
            wl.Shim.flush()
            batch = ffi.queue_swap(q, move batch) // flush can hang up a client
            if batch.events.is_empty() { break }
        }
        for e in batch.events { handle(mut s, e, batch) }
        continue()
    }
    if timers.due_of(SLOT_FRAME) is .None && wants_frame(s) {
        timers.set(SLOT_FRAME, .Some(std.sys.Clock.now() + FRAME_NS))
    }
    let _ = std.sys.Poll.wait_timers(mut poller, mut timers, mut ready, .None)?
    for ev in ready {
        if ev.token.raw == 1 { let _ = wl.Shim.dispatch() }
        if ev.token.raw == 2 { running = false }
    }
    let now = std.sys.Clock.now()
    while timers.pop_due(now) is .Some(slot) {
        if slot == SLOT_FRAME { tick(mut s, (now / 1_000_000).to_u32()) }
    }
}
```

**Startup:** `queue_new`, `Shim.open(q)` (returns the epoll fd), `wl.register()`,
keymap, globals, `Shim.socket()`, then register the epoll fd (token 1) and a
`std.sys.Signals` watcher for `Int` and `Term` (token 2). Tables must be registered
before any global. **Shutdown:** close the poller, `Shim.close()`, then
`std.hot.box_drop<Batch>(q)`; `close` still queues events, so the box goes last.

Order matters within a turn:

1. **Drain until empty.** Handling events can queue more.
2. **Flush configures.** This matches wlroots, which sends them from an idle source,
   so several state changes in one turn collapse into one configure.
   `// ref: wlroots/types/xdg_shell/wlr_xdg_surface.c:wlr_xdg_surface_schedule_configure`
3. **`bw_flush`, then check the queue again.** When a write fails (e.g. `EPIPE`),
   `wl_display_flush_clients` destroys that client synchronously. This queues `EV_GONE`
   and `EV_CLIENT_GONE` and removes the client's fd from the epoll set, so nothing would
   wake the poller for them. Repeat 1–3 until a flush leaves the queue empty.
   `// ref: wayland/src/wayland-server.c:wl_display_flush_clients`
4. **Wait.** Never block with events queued. `// ref: owl/src/owl.c:owl_display_run`
5. **Dispatch**, which only fills the queue.

Later fds (IPC socket, libinput, DRM) each get a `Token` in the same poller. Timers
(frame tick, the 200 ms transaction timeout) each get a `TimerHeap` slot. Nothing runs
periodically, so idle means no wakeups.
`// ref: sway/sway/server.c:txn_timeout_ms`

Event handling:

```blood
fn handle(mut s: State, e: ffi.Event, batch: ffi.Batch) needs { wl.Shim, std.sys.Stdio, std.os.Libc } {
    let a = batch.args_of(e)
    if s.trace { std.sys.Stdio.eprintln("ev kind=${e.kind} iface=${e.iface} op=${e.op} args=${a.len()}") }
    if e.kind == ffi.EV_GONE { gone(mut s, e) }
    else if e.kind == ffi.EV_CLIENT_GONE { let _ = s.dead.remove(e.client) }
    else if s.dead.contains(e.client) { if e.kind == ffi.EV_REQUEST { wl.close_fds(e.iface, e.op, a) } }
    else if e.kind == ffi.EV_BIND { on_bind(mut s, e.iface, e.target, a[0], a[1].to_i32()) }
    else if e.kind == ffi.EV_SYNC {
        wl.WlCallback { raw: e.target }.send_done(wl.Shim.serial())
        wl.Shim.destroy(e.target)
    } else if e.kind == ffi.EV_REQUEST {
        try { request(mut s, e, a, batch.bytes_of(e))? } catch {
            std.Malformed { .. } => {
                wl.close_fds(e.iface, e.op, a)
                reject(mut s, e.client, e.target, 1, c"malformed request")
            }
        }
    }
}
```

Blood has no `setenv`. Spawned clients get `WAYLAND_DISPLAY` and `SWAYSOCK` through
`std.sys.Command.env`, which replaces the whole environment, so start from
`std.sys.Env.vars()`. `// ref: sway/sway/main.c:WAYLAND_DISPLAY`

---

## 6. `tools/wlgen`

Full source: Appendix C. It reads XML with first-party `pkg/xml` (`xml.Scanner`) and
writes one file, `src/wl/gen.blood`, which is checked in.

**It must be a standalone package, not a workspace member.** In a shared workspace,
compositor code that references a not-yet-generated name stops the whole workspace
loading, including the generator. It has its own `package.lock`.

```sh
tools/wlgen/generate.sh           # regenerate
tools/wlgen/generate.sh --check   # fail on drift
```

To add a protocol, append its XML path to `generate.sh`. All files go through one run,
so cross-file references (`xdg_wm_base.get_xdg_surface` takes a `wl_surface`) resolve
to one index space.

For each interface it emits:

- **Index:** `pub const WL_SURFACE: u32 = 13`, matched against `Event.iface`.
- **Table rows**, inside `register()`. `c"..."` literals are static, so C may keep them:
  ```blood
  Shim.iface(5, c"wl_shm", 3, 2, 1)
  Shim.msg(5, 0, c"create_pool", c"nhi", [4, -1, -1])
  Shim.msg(5, 1, c"release", c"2", [])
  Shim.msg(5, 2, c"format", c"u", [-1])
  ```
- **Typed handle:** `@derive(Copy, Eq, Hash, Show) pub struct WlSurface { pub raw: u64 }`.
- **Requests:** an enum plus a decoder, which fails `std.Malformed` on a bad opcode or
  invalid UTF-8:
  ```blood
  pub fn WlShmPool.decode(op: u32, a: [u64], b: [u8]) -> WlShmPoolRequest fails { std.Malformed } {
      match op {
          0 => WlShmPoolRequest.CreateBuffer { id: WlBuffer { raw: a[0] }, offset: a[1].to_i32(), width: a[2].to_i32(), height: a[3].to_i32(), stride: a[4].to_i32(), format: a[5].to_u32() },
          1 => WlShmPoolRequest.Destroy,
          2 => WlShmPoolRequest.Resize { size: a[0].to_i32() },
          _ => { fail std.Malformed { at: op.to_u64() } }
      }
  }
  ```
- **Events:** typed senders over `wl_resource_post_event_array`:
  ```blood
  pub fn WlOutput.send_name(me: WlOutput, name: str) needs { Shim } {
      let b = std.bytes.Bytes.new()
      let args: [u64; 1] = [put_text(mut b, name)]
      let _ = Shim.post(me.raw, 4, args, b.view_of())
  }
  ```
- **Enum values** as `u32` constants, and one `close_fds(iface, op, args)`.

Notes:

- `bw_post` skips events newer than the client's bound version, so callers do not
  check versions for events. They still must for *enum values* (e.g. tiled states).
- `wl_display` and `wl_registry` are generated for the tables only. Do not call their
  decoders: libwayland owns those objects, and `bind`'s expanded `usun` arguments do
  not match the generated field indices.
- `wayland.xml` and `xdg-shell.xml` produce 1484 lines. Count generated code
  separately from the 25–35k hand-written budget.

---

## 7. Phase 1 headless compositor

### 7.1 Globals

Advertise in this order. "Without it" is `foot` 1.29.0's observed result.

| Global | Version | Sway 1.12 | Without it |
|---|---|---|---|
| `wl_compositor` | 4 | 6 | exit 230, "no compositor" |
| `wl_subcompositor` | 1 | 1 | exit 230, "no sub compositor" |
| `wl_shm` | 1 | 2 | exit 230, "no shared memory buffers interface" |
| `wl_data_device_manager` | 3 | 3 | exit 230, "no clipboard available" |
| `wl_seat` | 8 | 9 | exit 230, "no seats available" |
| `xdg_wm_base` | 5 | 5 | exit 230, "no XDG shell interface" |
| `wl_output` (one per output) | 4 | 4 | exit 230, "no monitors available" |

Versions below Sway's are deliberate. Raise one only together with the requests and
events it adds.

`// ref: sway/sway/server.c:SWAY_XDG_SHELL_VERSION`
`// ref: wlroots/types/seat/wlr_seat.c:SEAT_VERSION`
`// ref: wlroots/types/output/output.c:OUTPUT_VERSION`

The oracle fixture binds `wl_compositor` v4, `wl_shm` v1 and `xdg_wm_base` v1.
`// ref: oracle/contrib/xdg-toplevel-fixture.c:registry_global`

**Socket:** try `wayland-1` to `wayland-32`, never `wayland-0`. The oracle takes the
first `wayland-*` entry in `XDG_RUNTIME_DIR`, so create exactly one.
`// ref: sway/sway/server.c:name_candidate`
`// ref: oracle/contrib/sway-ipc-run:find_display`

### 7.2 Outputs: last first

`WLR_HEADLESS_OUTPUTS=N` creates `HEADLESS-1..N`, but wlroots prepends each to its
list and announces from the head. Sway therefore sees `HEADLESS-N` first, and it gets
workspace 1. The oracle depends on this.

```blood
for i in 0..n { let _ = wl.Shim.global(wl.WL_OUTPUT, 4, TOKEN_OUTPUT + n - i) }
```

- Feed the tree's "new output" path in the same order.
- Outputs created after startup are announced immediately, as the next number.
- Unset or invalid `WLR_HEADLESS_OUTPUTS` means 1. `0` is valid.
- Default mode is 1280x720 at 60 Hz; the config's `output * mode` then applies.
- `wl_output` bind sends: geometry (make and model `Unknown`), mode, scale, name,
  description (`Headless output N`), done.

`// ref: wlroots/backend/headless/output.c:wlr_headless_add_output`
`// ref: wlroots/backend/headless/backend.c:backend_start`
`// ref: wlroots/backend/backend.c:parse_outputs_env`
`// ref: wlroots/types/output/output.c:output_bind`
`// ref: oracle/contrib/sway-ipc-run:fake_output_name`

Headless never renders. Frame callbacks fire on a 16 ms timer armed only while a
callback is pending; wlroots uses the same delay.
`// ref: wlroots/backend/headless/output.c:output_update_refresh`

### 7.3 Seat and keymap

```blood
pub extern service Xkb {
    fn context_new(flags: i32) -> Option<std.ffi.Ptr<u8>> = "xkb_context_new"
    fn context_unref(c: std.ffi.Ptr<u8>) = "xkb_context_unref"
    fn keymap_from_names(c: std.ffi.Ptr<u8>, names: Option<std.ffi.Ptr<u8>>, flags: i32) -> Option<std.ffi.Ptr<u8>> = "xkb_keymap_new_from_names"
    fn keymap_unref(k: std.ffi.Ptr<u8>) = "xkb_keymap_unref"
    fn keymap_string(k: std.ffi.Ptr<u8>, format: i32) -> Option<std.ffi.CStr> = "xkb_keymap_get_as_string"
    fn free(p: u64) = "free"
    fn memfd_create(name: std.ffi.CStr, flags: u32) -> i32 fails { std.os.Errno } = "memfd_create"
}

const MFD_CLOEXEC_ALLOW_SEALING: u32 = 3
const F_ADD_SEALS: i32 = 1033
const F_SEAL_ALL: i32 = 15
```

On `wl_seat` bind, send capabilities (keyboard and pointer) and name `seat0`. On
`get_keyboard`, send `keymap`, then `repeat_info(25, 600)`.

```blood
priv fn sealed_memfd(data: [u8]) -> i32 needs { Xkb, std.os.Libc } fails { std.os.Errno } {
    let raw = Xkb.memfd_create(c"bloodward-keymap", MFD_CLOEXEC_ALLOW_SEALING)?
    errdefer std.os.close_quiet(std.os.from_raw(raw))
    std.os.write_raw_all(raw, data)?
    let _ = std.os.Libc.fcntl(raw, F_ADD_SEALS, F_SEAL_ALL)?
    raw
}

/// Sealed memfd holding the default keymap text plus its NUL, and that size.
pub fn keymap_memfd() -> (i32, u32) needs { Xkb, std.os.Libc } {
    let .Some(ctx) = Xkb.context_new(0) else { return (-1, 0) }
    defer Xkb.context_unref(ctx)
    let .Some(map) = Xkb.keymap_from_names(ctx, .None, 0) else { return (-1, 0) }
    defer Xkb.keymap_unref(map)
    let .Some(text) = Xkb.keymap_string(map, 1) else { return (-1, 0) }
    let bytes = std.bytes.of_str(text.to_str() ?? "")
    Xkb.free(text.as_ptr())
    bytes.push(0)
    (sealed_memfd(bytes) ?? -1, bytes.len().to_u32())
}
```

- Size includes the trailing NUL.
- One fd serves all clients; libwayland duplicates it when sending. wlroots shares a
  read-only fd, and we share a sealed one. Both stop a client changing another's keymap.
- Clients must map it `MAP_PRIVATE`, which `wl_keyboard` v7 and later requires.
  Write-sealed memory refuses a shared writable mapping.

`// ref: wlroots/types/wlr_keyboard.c:wlr_keyboard_set_keymap`
`// ref: wlroots/types/seat/wlr_seat_keyboard.c:seat_client_create_keyboard`
`// ref: owl/src/input.c:create_keymap_fd`

### 7.4 Surfaces and shm

- Surface state is double-buffered: requests edit `pending`, `commit` applies it.
  A commit without `attach` keeps the current buffer; `attach(null)` removes it.
- Validate `set_buffer_transform` (0–7) and `set_buffer_scale` (> 0).
- Headless needs only buffer *dimensions*. Do not map the pool: record its size, close
  the fd, and keep each `wl_buffer`'s width and height.
- `create_buffer` posts `invalid_stride` unless `offset >= 0`, `width > 0`,
  `height > 0`, `stride >= width * 4` and `offset + stride * height <= pool size`
  (compute in `i64`). Accept only formats 0 (ARGB8888) and 1 (XRGB8888), otherwise
  `invalid_format`. `resize` must not shrink the pool.
- Send `wl_buffer.release` when a newer buffer replaces it.
- Phase 3 must map pools and handle `SIGBUS` from a truncated file.

`// ref: wlroots/types/wlr_compositor.c:surface_handle_commit`
`// ref: wlroots/types/wlr_shm.c:pool_handle_create_buffer`
`// ref: owl/src/owl.c:shm_pool_create_buffer`

### 7.5 `xdg-shell` lifecycle

Per `xdg_surface`: `initialized`, `configured`, `mapped`, `scheduled`, the unacked
`serials`, and the committed `acked` serial.

| Step | Client | bloodward |
|---|---|---|
| 1 | `get_xdg_surface`, `get_toplevel`, properties | record only; **send nothing** |
| 2 | first `commit`, no buffer | `initialized`; schedule a configure, size 0x0 |
| 3 | | end of turn: `wm_capabilities` (v5+), `toplevel.configure`, `xdg_surface.configure(serial)` |
| 4 | `ack_configure(serial)` | drop serials up to and including it; `configured` |
| 5 | `commit` with a buffer | map: insert into the tree, compute layout |
| 6 | | configure with the real size, activated and tiled states |
| 7 | ack, `commit` | apply the acked serial; release the transaction if it matches |

Rules:

- **The acked serial takes effect on commit, not on ack.** Keep a pending copy.
- **The barrier compares serials for equality.** Sway releases a container when the
  committed serial equals the one its transaction sent, or after 200 ms. The fixture
  acks and commits at once so this settles quickly.
- **Tiled states** need `xdg_toplevel` v2. Below that, Sway sends `maximized`.
- **Unmapping** (commit with a null buffer) resets `initialized`, `configured` and
  the serial list, so the client must start again from step 2.
- **Popups** follow the same sequence. Their first configure carries the
  positioner's geometry and needs a complete positioner.

owl sends its first configure from `get_toplevel`. Do not copy that; follow wlroots.
`// ref: owl/src/owl.c:xdg_surface_get_toplevel`

Protocol errors:

| Condition | Object | Error |
|---|---|---|
| Buffer committed before any ack | `xdg_surface` | `unconfigured_buffer` |
| Ack of an unknown serial | `xdg_wm_base` | `invalid_surface_state` |
| `xdg_surface` used without a role | `xdg_surface` | `not_constructed` |
| Second role, or a different role | `xdg_wm_base` | `role` |
| `xdg_surface` destroyed before its role object | `xdg_surface` | `defunct_role_object` |
| Window geometry not positive | `xdg_surface` | `invalid_size` |
| Min or max size negative, or a nonzero max below its min: `(max_w > 0 && max_w < min_w) \|\| (max_h > 0 && max_h < min_h)`. Checked at commit; a max of 0 means unbounded | `xdg_toplevel` | `invalid_size` |
| `set_parent` creates a loop | `xdg_toplevel` | `invalid_parent` |
| Incomplete positioner | `xdg_wm_base` | `invalid_positioner` |

Store the owning `XdgWmBase` handle on each `xdg_surface`; several errors go there.
An unmapped parent in `set_parent` counts as no parent.

`// ref: wlroots/types/xdg_shell/wlr_xdg_surface.c:xdg_surface_role_client_commit`
`// ref: wlroots/types/xdg_shell/wlr_xdg_surface.c:xdg_surface_handle_ack_configure`
`// ref: wlroots/types/xdg_shell/wlr_xdg_surface.c:reset_xdg_surface`
`// ref: wlroots/types/xdg_shell/wlr_xdg_surface.c:set_xdg_surface_role`
`// ref: wlroots/types/xdg_shell/wlr_xdg_toplevel.c:handle_xdg_toplevel_client_commit`
`// ref: wlroots/types/xdg_shell/wlr_xdg_toplevel.c:wlr_xdg_toplevel_set_parent`
`// ref: wlroots/types/xdg_shell/wlr_xdg_popup.c:create_xdg_popup`
`// ref: sway/sway/desktop/xdg_shell.c:handle_commit`
`// ref: sway/sway/desktop/xdg_shell.c:set_tiled`
`// ref: sway/sway/desktop/transaction.c:transaction_notify_view_ready_by_serial`
`// ref: oracle/contrib/xdg-toplevel-fixture.c:surface_configure`

---

## 8. Coding units

Run commands from the repository root inside `nix develop`. Caps count hand-written
lines, excluding tests.

```text
U0 ─┬─ U1 ─┬─ U3 ─┬─ U4 ─┐
    └─ U2 ─┘      ├─ U5 ─┼─ U7
                  └─ U6 ─┘
```

| Unit | Files | Cap | Depends on |
|---|---|---|---|
| **U0** Build setup | `flake.nix` (§2.2), `package.blood` (§2.1), stub `src/ffi/shim.c` (create and destroy a display) and `src/main.blood` that calls it | 40 | none |
| **U1** Shim and queue | `src/ffi/shim.c` (A), `src/ffi/queue.blood` (B), `src/ffi/queue_tests.blood` | 400 + 90 | U0 |
| **U2** wlgen | `tools/wlgen/**` (C), `src/wl/rt.blood` (B), generated `src/wl/gen.blood`, `src/wl/gen_tests.blood` | 350 + 80 | U0 |
| **U3** Loop and client test | `src/main.blood`, `src/wayland/server.blood` (`State`, `handle`, loop), `tests/probe.c`, `tests/run-client.sh` | 250 + 120 | U1, U2 |
| **U4** Surfaces and shm | `src/wayland/{compositor,subcompositor,shm}.blood` and tests | 450 | U3 |
| **U5** Outputs, seat, data device | `src/backend/headless.blood`, `src/wayland/{output,seat,xkb,data_device}.blood` and tests | 500 | U3 |
| **U6** xdg-shell | `src/wayland/{xdg_shell,xdg_popup}.blood` and tests | 600 | U3 |
| **U7** Integration gate | `tests/gate.sh` | 100 | U4, U5, U6 |

U4–U6 all plug into `handle`. U3 must land a per-interface routing `match` with one
stub function per file, so the three can proceed without editing the same lines. Each
route calls its interface's generated decoder and passes the typed request to the
stub. This wires the decoders, which `blood lint` needs (see Verification).

`tests/run-client.sh CMD...` starts bloodward in a fresh `XDG_RUNTIME_DIR`, waits for
`wayland-1`, runs the client under `timeout`, sends `SIGTERM`, and prints both exit
codes and the server log.

### Verification

**U0–U2:** `blood check && blood test`. **U3 onward:** `blood check && blood lint &&
blood test`.

`blood lint` exits 1 on `unwired_export`: a public function that tests reach but
production code does not. Until U3 wires them, that is true of the queue API (U1) and
of the decoders in `gen_tests.blood` (U2). The standalone `tools/wlgen` package has no
such gap and is linted from U2.

**U0**
```sh
blood build bloodward.main -o /tmp/bw && /tmp/bw    # starts; no missing .so
```

**U1**
```sh
cc -std=c11 -O2 -Wall -Wextra -Werror -c src/ffi/shim.c -o /dev/null
test "$(wc -l < src/ffi/shim.c)" -le 400
blood test -k queue_swap
```

**U2**
```sh
tools/wlgen/generate.sh --check
(cd tools/wlgen && blood check && blood lint && blood test)
blood test -k decode
```

**U3**: `tests/probe.c` is a libwayland client (`wayland-scanner` generates its
`xdg-shell` code). U3 writes every mode, so later units need not edit it, but runs only
the modes that pass against its stubs:

| Mode | Client does | Passes when | Run by |
|---|---|---|---|
| `malformed` | creates an `xdg_toplevel`, then sends `set_title("\xff")` and `sync` in one write and stays silent | the first message on the wire is `wl_display.error`, then EOF | U3 |
| `shut-rd` | `shutdown(fd, SHUT_RD)`, sends `sync`, keeps the socket open | the server logs `EV_CLIENT_GONE` (kind 5) while the client is still alive | U3 |
| `order` | binds `wl_shm`, syncs | every `format` event precedes sync `done` | U4 |
| `outputs` | binds every `wl_output` | prints names in arrival order | U5 |
| `bad-request` | attaches and commits a buffer before any configure, then stays silent | `unconfigured_buffer`, then EOF | U7 |

```sh
tests/run-client.sh ./probe malformed
tests/run-client.sh ./probe shut-rd      # server runs with event tracing on
```
U3 advertises `wl_compositor` and `xdg_wm_base` with binds that send nothing. That is
enough: the shim creates the child objects and the generated decoder rejects the
string. `malformed` also covers §3.2: without the interposition, sync `done` comes first.
Check this with `recv(MSG_PEEK)` on the socket, because libwayland-client reports the
error before it dispatches a queued `done`, which hides the inversion. `shut-rd` covers the second queue check in §5.
`SIGTERM` exits 0 and removes the socket.

**U4**: unit tests for each `create_buffer` rejection, commit without attach, and
attach(null). No fd growth after 100 pools.
```sh
tests/run-client.sh ./probe order
```

**U5**
```sh
WLR_HEADLESS_OUTPUTS=3 tests/run-client.sh ./probe outputs
# HEADLESS-3, HEADLESS-2, HEADLESS-1
```
Unit tests for `WLR_HEADLESS_OUTPUTS` unset, `0`, `3` and `x`.

**U6**: one unit test per row of both §7.5 tables, asserting on state and on the
events that would be sent. This includes `unconfigured_buffer`, and a nonzero min size
with max 0, which must be accepted. The end-to-end `bad-request` probe needs U4's
buffers as well, so it runs in U7.

**U7**
```sh
blood build bloodward.main --asan -o /tmp/bw-asan
tests/gate.sh /tmp/bw-asan
```
The gate passes when:
1. `foot --app-id=fx sh -c 'sleep 9'` maps.
2. `xdg-toplevel-fixture app 0 0 0 0 1` maps two toplevels.
3. 200 fixture clients killed with `SIGKILL` leave the server fd count unchanged.
4. `voluntary_ctxt_switches` in `/proc/PID/status` is unchanged over 3 idle seconds.
5. `probe bad-request` gets `unconfigured_buffer`, then EOF while silent.
6. `SIGTERM` exits 0 with no ASan or LeakSanitizer report.

Running `sway-ipc-run` itself comes later. It waits for `SWAYSOCK`, which needs the IPC
unit, and `SwayAdapter` accepts only the pinned Sway commit, so bloodward also needs
its own adapter there. `// ref: oracle/contrib/sway-ipc-run:check_started_build`

---

## 9. Evidence

Results from the prototype:

| Check | Result |
|---|---|
| Shim at `-O2 -Wall -Wextra -Werror` | clean |
| `blood check`, `blood test` | pass; 3 compositor tests, 1 wlgen test |
| `foot` 1.29.0 | maps |
| Oracle `xdg-toplevel-fixture`, with parent | maps both toplevels |
| Sync ordering | inverted without §3.2, correct with it |
| Deferred error, silent client | stayed connected without §3.3, EOF with it |
| Invalid UTF-8 title plus `sync`, on U3 stubs | `sync` done first without §3.2, error first with it |
| Client gone during flush (`shut-rd`) | `EV_CLIENT_GONE` stranded without the second queue check in §5, handled at once with it |
| Fd argument of a request rejected in the dispatcher | leaked without `close_args_fds`, closed with it |
| `blood lint` | 6 `unwired_export` warnings on U1+U2 alone; clean with U3 stubs that decode |
| 3 outputs | `HEADLESS-3`, `-2`, `-1` |
| ASan, 200 fixture clients (`SIGKILL`) + 200 erroring clients | exit 0, no reports, 12 fds before and after |
| Idle for 3 s | 0 context switches |
| `--opt 3 --lto thin` binary | 296 KB |

## 10. Not verified

- **aarch64.** Everything ran on x86_64. The slot encoding assumes little-endian.
- **`bw_create`, `bw_global_remove`, `bw_version`** compile but were not exercised. The
  first user of each (data offers, output removal) should test it.
- **Protocol breadth.** The prototype did not implement §7.4's validation, popups,
  subsurfaces, tiled states, the unmap reset, applying the acked serial at commit, or most §7.5 errors. Those come from
  reading wlroots and Sway, not from running this code.
- **Zero-allocation draining** is a design goal; it was not profiled.
- **`struct wl_resource` layout** (§3.2) is public but deprecated. Recheck on wayland
  upgrades; the U3 `malformed` and U4 `order` probes catch a break.
- **Reference versions.** The local `sway` and `wlroots` checkouts are not at the
  oracle's pinned commits. Both pins (`oracle/pins.toml`) are present in those
  repositories for checking disputed behaviour.

---

## Appendix A: `src/ffi/shim.c`

```c
/* bloodward C shim: libwayland trampolines only. No protocol or WM logic.
 * Hard cap 400 lines. Single display, single thread. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <wayland-server.h> /* not -core.h: public struct wl_resource layout */

enum { EV_REQUEST, EV_BIND, EV_SYNC, EV_GONE, EV_CLIENT, EV_CLIENT_GONE };
enum { MAX_ARGS = 20, MAX_BYTES = 4096 };
#define NIL UINT64_MAX /* null string/array slot */

/* Blood @c_fn: append one record to the std.hot queue `q`. Nothing else. */
extern void bw_on_event(uint64_t q, uint32_t kind, uint32_t iface, uint32_t op,
	uint64_t client, uint64_t target, const uint64_t *args, size_t nargs,
	const uint8_t *bytes, size_t nbytes);

static struct {
	struct wl_display *display;
	struct wl_event_loop *loop;
	struct wl_listener client_created;
	struct wl_list globals;
	uint64_t queue;
	struct wl_interface *ifaces;
	uint32_t n_ifaces;
} bw;

/* ---- generational handles: a stale handle is NULL, never a dangling pointer */
struct slot { struct wl_resource *r; uint32_t gen, next; };
static struct slot *slots;
static uint32_t n_slots, free_slot; /* index 0 reserved: handle 0 == null */

static struct wl_resource *res_get(uint64_t h) {
	uint32_t i = (uint32_t)h;
	return i && i < n_slots && slots[i].gen == (uint32_t)(h >> 32) ? slots[i].r : NULL;
}

static uint64_t res_handle(struct wl_resource *r) {
	return r ? (uint64_t)(uintptr_t)wl_resource_get_user_data(r) : 0;
}

/* `r` names the interface index for Blood's decoder; NULL for client events */
static void emit(uint32_t kind, struct wl_resource *r, uint32_t op, struct wl_client *c,
		const uint64_t *args, size_t n, const uint8_t *bytes, size_t nb) {
	uint32_t iface = UINT32_MAX; /* library-owned interface: wl_callback from sync */
	if (r) {
		uintptr_t at = (uintptr_t)wl_resource_get_interface(r), base = (uintptr_t)bw.ifaces;
		if (at >= base && at < base + bw.n_ifaces * sizeof(*bw.ifaces))
			iface = (uint32_t)((at - base) / sizeof(*bw.ifaces));
	}
	bw_on_event(bw.queue, kind, iface, op, (uintptr_t)c, res_handle(r), args, n, bytes, nb);
}

static void on_res_destroy(struct wl_resource *r) {
	uint64_t h = res_handle(r);
	struct slot *s = &slots[(uint32_t)h];
	s->r = NULL;
	s->gen++;
	s->next = free_slot;
	free_slot = (uint32_t)h;
	emit(EV_GONE, r, 0, wl_resource_get_client(r), NULL, 0, NULL, 0);
}

static int dispatch(const void *impl, void *target, uint32_t op,
	const struct wl_message *msg, union wl_argument *a);

static uint64_t res_new(struct wl_client *c, const struct wl_interface *iface,
		int version, uint32_t id) {
	if (!free_slot) {
		uint32_t old = n_slots, cap = old ? old * 2 : 256;
		struct slot *grown = realloc(slots, cap * sizeof(*slots));
		if (!grown) return 0;
		slots = grown;
		memset(slots + old, 0, (cap - old) * sizeof(*slots));
		for (uint32_t i = cap; i-- > (old ? old : 1);) {
			slots[i].gen = 1;
			slots[i].next = free_slot;
			free_slot = i;
		}
		n_slots = cap;
	}
	if (version > iface->version) version = iface->version;
	struct wl_resource *r = wl_resource_create(c, iface, version, id);
	if (!r) return 0;
	uint32_t i = free_slot;
	free_slot = slots[i].next;
	slots[i].r = r;
	uint64_t h = (uint64_t)slots[i].gen << 32 | i;
	wl_resource_set_dispatcher(r, dispatch, &bw, (void *)(uintptr_t)h, on_res_destroy);
	return h;
}

/* Early rejection: libwayland forgets fd arguments once the dispatcher returns. */
static void close_args_fds(const char *sig, const union wl_argument *a) {
	for (; *sig; sig++) {
		if (!strchr("iufhosna", *sig)) continue; /* since-version digits and '?' */
		if (*sig == 'h') close(a->h);
		a++;
	}
}

/* ---- request -> queue. new_id resources MUST exist before we return: the next
 * message in the same socket read may already target them. */
static int dispatch(const void *impl, void *target, uint32_t op,
		const struct wl_message *msg, union wl_argument *a) {
	(void)impl;
	struct wl_resource *r = target;
	struct wl_client *c = wl_resource_get_client(r);
	uint64_t slot[MAX_ARGS];
	uint8_t bytes[MAX_BYTES];
	size_t n = 0, nb = 0;
	for (const char *s = msg->signature; *s; s++) {
		const void *data = NULL;
		size_t len = 0;
		switch (*s) {
		case 'i': slot[n] = (uint64_t)(int64_t)a[n].i; break;
		case 'u': slot[n] = a[n].u; break;
		case 'f': slot[n] = (uint64_t)(int64_t)a[n].f; break;
		case 'h': slot[n] = (uint64_t)(int64_t)a[n].h; break; /* ownership moves */
		case 'o': slot[n] = res_handle((struct wl_resource *)a[n].o); break;
		case 'n':
			slot[n] = res_new(c, msg->types[n], wl_resource_get_version(r), a[n].n);
			if (!slot[n]) {
				close_args_fds(msg->signature, a);
				wl_client_post_no_memory(c);
				return 0;
			}
			break;
		case 's':
			data = a[n].s;
			len = data ? strlen(a[n].s) : 0;
			break;
		case 'a':
			data = a[n].a ? a[n].a->data : NULL;
			len = a[n].a ? a[n].a->size : 0;
			if (a[n].a && !data) data = "";
			break;
		default: continue; /* since-version digits and '?' */
		}
		if (*s == 's' || *s == 'a') {
			if (len > MAX_BYTES - nb) {
				close_args_fds(msg->signature, a);
				wl_client_post_implementation_error(c, "oversized request");
				return 0;
			}
			slot[n] = data ? (uint64_t)nb << 32 | len : NIL;
			if (len) memcpy(bytes + nb, data, len);
			nb += len;
		}
		n++;
	}
	emit(EV_REQUEST, r, op, c, slot, n, bytes, nb);
	return 0;
}

struct global { struct wl_list link; struct wl_global *g; uint32_t iface; uint64_t token; };

static void on_bind(struct wl_client *c, void *data, uint32_t version, uint32_t id) {
	const struct global *g = data;
	uint64_t h = res_new(c, &bw.ifaces[g->iface], (int)version, id);
	if (!h) {
		wl_client_post_no_memory(c);
		return;
	}
	uint64_t args[2] = { g->token, version };
	emit(EV_BIND, res_get(h), 0, c, args, 2, NULL, 0);
}

/* ---- wl_display.sync interposition: libwayland answers sync inside dispatch,
 * which would overtake every event Blood has yet to send. Queue it instead. */
static struct wl_display_interface display_impl;

static void on_sync(struct wl_client *c, struct wl_resource *r, uint32_t id) {
	(void)r;
	uint64_t h = res_new(c, &wl_callback_interface, 1, id);
	if (h) emit(EV_SYNC, res_get(h), 0, c, NULL, 0, NULL, 0);
	else wl_client_post_no_memory(c);
}

static void on_client_gone(struct wl_listener *l, void *data) {
	emit(EV_CLIENT_GONE, NULL, 0, data, NULL, 0, NULL, 0);
	free(l);
}

static void on_client(struct wl_listener *l, void *data) {
	(void)l;
	struct wl_client *c = data;
	struct wl_resource *d = wl_client_get_object(c, 1);
	const struct wl_display_interface *orig = d->object.implementation;
	display_impl.sync = on_sync;
	display_impl.get_registry = orig->get_registry;
	wl_resource_set_implementation(d, &display_impl, d->data, d->destroy);
	struct wl_listener *gone = calloc(1, sizeof(*gone));
	if (!gone) {
		wl_client_post_no_memory(c);
		return;
	}
	gone->notify = on_client_gone;
	wl_client_add_destroy_late_listener(c, gone);
	emit(EV_CLIENT, NULL, 0, c, NULL, 0, NULL, 0);
}

/* ---- display */
int32_t bw_open(uint64_t queue) {
	bw.queue = queue;
	wl_list_init(&bw.globals);
	bw.display = wl_display_create();
	if (!bw.display) return -1;
	bw.loop = wl_display_get_event_loop(bw.display);
	bw.client_created.notify = on_client;
	wl_display_add_client_created_listener(bw.display, &bw.client_created);
	return wl_event_loop_get_fd(bw.loop);
}

/* ref: sway/sway/server.c:server_init -- wayland-1..32, never wayland-0 */
int32_t bw_socket(void) {
	char name[16];
	for (int i = 1; i <= 32; i++) {
		snprintf(name, sizeof(name), "wayland-%d", i);
		if (wl_display_add_socket(bw.display, name) == 0) return i;
	}
	return -1;
}

int32_t bw_dispatch(void) { return wl_event_loop_dispatch(bw.loop, 0); }
void bw_flush(void) { wl_display_flush_clients(bw.display); }
uint32_t bw_serial(void) { return wl_display_next_serial(bw.display); }

void bw_close(void) {
	struct global *g, *tmp;
	wl_display_destroy_clients(bw.display);
	wl_list_for_each_safe(g, tmp, &bw.globals, link) {
		wl_global_destroy(g->g);
		free(g);
	}
	wl_display_destroy(bw.display);
	bw.display = NULL;
}

/* `token` comes back in EV_BIND args[0]; 0 on failure, 1 on success */
int32_t bw_global(uint32_t iface, int32_t version, uint64_t token) {
	struct global *g = iface < bw.n_ifaces ? calloc(1, sizeof(*g)) : NULL;
	if (!g) return 0;
	g->iface = iface;
	g->token = token;
	g->g = wl_global_create(bw.display, &bw.ifaces[iface], version, g, on_bind);
	if (!g->g) {
		free(g);
		return 0;
	}
	wl_list_insert(&bw.globals, &g->link);
	return 1;
}

/* Withdraws the advertisement only. The record stays until bw_close because a
 * client may already have a bind in flight. */
void bw_global_remove(uint64_t token) {
	struct global *g;
	wl_list_for_each(g, &bw.globals, link)
		if (g->token == token) wl_global_remove(g->g);
}

/* ---- queue -> client */
int32_t bw_post(uint64_t h, uint32_t op, const uint64_t *slot, size_t n,
		const uint8_t *bytes, size_t nb) {
	struct wl_resource *r = res_get(h);
	if (!r) return 0;
	const struct wl_interface *iface = wl_resource_get_interface(r);
	if (op >= (uint32_t)iface->event_count) return -1;
	const char *sig = iface->events[op].signature;
	int since = atoi(sig); /* no leading digits -> 0 */
	if (since > wl_resource_get_version(r)) return 0;
	union wl_argument a[MAX_ARGS];
	struct wl_array arr[MAX_ARGS];
	size_t k = 0;
	for (; *sig; sig++) {
		if (!strchr("iufhosna", *sig)) continue;
		if (k >= n || k >= MAX_ARGS) return -1;
		uint64_t v = slot[k], off = v >> 32, len = (uint32_t)v;
		if ((*sig == 's' || *sig == 'a') && v != NIL && off + len > nb) return -1;
		switch (*sig) {
		case 'o': case 'n':
			a[k].o = (struct wl_object *)res_get(v);
			if (v && !a[k].o) return 0; /* argument died: drop the event */
			break;
		case 's':
			if (v != NIL && (off + len >= nb || bytes[off + len])) return -1;
			a[k].s = v == NIL ? NULL : (const char *)bytes + off;
			break;
		case 'a':
			arr[k] = (struct wl_array){ .size = len, .data = (void *)(bytes + off) };
			a[k].a = &arr[k];
			break;
		default: a[k].u = (uint32_t)v; break;
		}
		k++;
	}
	wl_resource_post_event_array(r, op, a);
	return 1;
}

/* Called while draining, never inside dispatch, so libwayland will not notice the
 * error until the client speaks again: flush it and hang up ourselves. */
void bw_error(uint64_t h, uint32_t code, const char *msg) {
	struct wl_resource *r = res_get(h);
	if (!r) return;
	struct wl_client *c = wl_resource_get_client(r);
	wl_resource_post_error(r, code, "%s", msg);
	wl_client_flush(c);
	wl_client_destroy(c);
}

void bw_destroy(uint64_t h) {
	struct wl_resource *r = res_get(h);
	if (r) wl_resource_destroy(r);
}

/* server-created object (e.g. wl_data_offer) on the client and version of `like` */
uint64_t bw_create(uint64_t like, uint32_t iface) {
	struct wl_resource *r = res_get(like);
	if (!r || iface >= bw.n_ifaces) return 0;
	return res_new(wl_resource_get_client(r), &bw.ifaces[iface], wl_resource_get_version(r), 0);
}

int32_t bw_version(uint64_t h) {
	struct wl_resource *r = res_get(h);
	return r ? wl_resource_get_version(r) : 0;
}

/* ---- wl_interface tables, filled once by wlgen output; never freed */
int32_t bw_proto(uint32_t n) {
	bw.ifaces = calloc(n, sizeof(*bw.ifaces));
	bw.n_ifaces = bw.ifaces ? n : 0;
	return bw.ifaces ? 0 : -1;
}

void bw_iface(uint32_t i, const char *name, int32_t version, int32_t requests, int32_t events) {
	struct wl_message *m = calloc((size_t)(requests + events) + 1, sizeof(*m));
	if (!m || i >= bw.n_ifaces) abort();
	bw.ifaces[i] = (struct wl_interface){ name, version, requests, m, events, m + requests };
}

/* m counts requests first, then events; types are interface indices, -1 = untyped */
void bw_msg(uint32_t i, uint32_t m, const char *name, const char *sig,
		const int32_t *types, size_t n) {
	const struct wl_interface **t = calloc(n + 1, sizeof(*t));
	if (!t || i >= bw.n_ifaces) abort();
	for (size_t k = 0; k < n; k++)
		if (types[k] >= 0) t[k] = &bw.ifaces[types[k]];
	((struct wl_message *)bw.ifaces[i].methods)[m] = (struct wl_message){ name, sig, t };
}
```

## Appendix B: Blood boundary

### `src/ffi/queue.blood`

```blood
namespace bloodward.ffi

pub const EV_REQUEST: u32 = 0
pub const EV_BIND: u32 = 1
pub const EV_SYNC: u32 = 2
pub const EV_GONE: u32 = 3
pub const EV_CLIENT: u32 = 4
pub const EV_CLIENT_GONE: u32 = 5

/// One callback, flattened. `args`/`bytes` are ranges into the batch's shared arenas.
@derive(Copy)
pub struct Event {
    pub kind: u32
    pub iface: u32
    pub op: u32
    pub client: u64
    pub target: u64
    priv arg_at: u64
    priv arg_len: u64
    priv byte_at: u64
    priv byte_len: u64
}

/// The queue half behind `std.hot`: C appends here while Blood drains the other half.
pub struct Batch {
    pub events: Vec<Event>
    priv args: Vec<u64>
    priv bytes: Vec<u8>
}

pub fn Batch.new() -> Batch {
    Batch { events: Vec.with_capacity(512), args: Vec.with_capacity(2048), bytes: Vec.with_capacity(4096) }
}
pub fn Batch.args_of(b: Batch, e: Event) -> [u64] { b.args.view_of()[e.arg_at..e.arg_at + e.arg_len] }
pub fn Batch.bytes_of(b: Batch, e: Event) -> [u8] { b.bytes.view_of()[e.byte_at..e.byte_at + e.byte_len] }
pub fn Batch.clear(mut b: Batch) {
    b.events.clear()
    b.args.clear()
    b.bytes.clear()
}
pub fn Batch.push(mut b: Batch, kind: u32, iface: u32, op: u32, client: u64, target: u64, args: [u64], bytes: [u8]) {
    b.events.push(Event {
        kind, iface, op, client, target
        arg_at: b.args.len(), arg_len: args.len()
        byte_at: b.bytes.len(), byte_len: bytes.len()
    })
    for a in args { b.args.push(a) }
    for x in bytes { b.bytes.push(x) }
}

/// Called by src/ffi/shim.c from inside `bw_dispatch`, `bw_destroy` and `bw_close`.
@c_fn("bw_on_event")
pub fn on_event(q: u64, kind: u32, iface: u32, op: u32, client: u64, target: u64, args: [u64], bytes: [u8]) {
    std.hot.with_box_mut<Batch, ()>(q) { (mut b: Batch) -> () => b.push(kind, iface, op, client, target, args, bytes) }
}

pub fn queue_new() -> u64 { std.hot.box_new<Batch>(Batch.new()) }

/// Swaps the filled half out for the drained `spare`. No C runs between the two calls.
pub fn queue_swap(q: u64, move spare: Batch) -> Batch {
    spare.clear()
    let full = std.hot.box_take<Batch>(q)
    std.hot.box_put<Batch>(q, move spare)
    full
}
```

### `src/wl/rt.blood`

```blood
namespace bloodward.wl

/// The whole libwayland-server surface Blood sees.
pub extern service Shim {
    fn open(queue: u64) -> i32 = "bw_open"
    fn socket() -> i32 = "bw_socket"
    fn dispatch() -> i32 = "bw_dispatch"
    fn flush() = "bw_flush"
    fn serial() -> u32 = "bw_serial"
    fn close() = "bw_close"
    fn global(iface: u32, version: i32, token: u64) -> i32 = "bw_global"
    fn global_remove(token: u64) = "bw_global_remove"
    fn post(target: u64, op: u32, args: [u64], bytes: [u8]) -> i32 = "bw_post"
    fn error(target: u64, code: u32, msg: std.ffi.CStr) = "bw_error"
    fn destroy(target: u64) = "bw_destroy"
    fn create(like: u64, iface: u32) -> u64 = "bw_create"
    fn version(target: u64) -> i32 = "bw_version"
    fn proto(n: u32) -> i32 = "bw_proto"
    fn iface(i: u32, name: std.ffi.CStr, version: i32, requests: i32, events: i32) = "bw_iface"
    fn msg(i: u32, m: u32, name: std.ffi.CStr, sig: std.ffi.CStr, types: [i32]) = "bw_msg"
}

/// Any resource whose interface the protocol leaves open.
@derive(Copy, Eq, Hash, Show)
pub struct Res { pub raw: u64 }

const NIL: u64 = std.u64.MAX

fn blob_view(slot: u64, b: [u8]) -> [u8] {
    if slot == NIL { return b[0..0] }
    let off = slot >> 32
    b[off..off + (slot & 0xffff_ffff)]
}
fn blob(slot: u64, b: [u8]) -> Vec<u8> { blob_view(slot, b).to_vec() }
fn text(slot: u64, b: [u8]) -> str fails { std.Malformed } { std.text.from_utf8_slice(blob_view(slot, b))? }
fn opt_text(slot: u64, b: [u8]) -> Option<str> fails { std.Malformed } {
    if slot == NIL { .None } else { .Some(text(slot, b)?) }
}
fn put_blob(mut out: std.bytes.Bytes, v: [u8]) -> u64 {
    let off = out.len()
    out.push_bytes(v)
    off << 32 | v.len()
}
fn put_text(mut out: std.bytes.Bytes, s: str) -> u64 {
    let off = out.len()
    out.push_str(s)
    out.push_byte(0)
    off << 32 | s.len()
}
fn put_opt_text(mut out: std.bytes.Bytes, s: Option<str>) -> u64 {
    if s is .Some(v) { put_text(mut out, v) } else { NIL }
}
```

### `src/ffi/queue_tests.blood`

```blood
namespace bloodward.ffi

test "queue_swap hands over events with their payload ranges" {
    let q = queue_new()
    on_event(q, EV_REQUEST, 5, 0, 1, 2, [7, 8], std.bytes.of_str("ab"))
    on_event(q, EV_GONE, 5, 0, 1, 2, [], [])
    let b = queue_swap(q, Batch.new())
    assert b.events.len() == 2
    assert b.args_of(b.events[0])[1] == 8
    assert b.bytes_of(b.events[0]).len() == 2
    assert b.args_of(b.events[1]).is_empty()
    b = queue_swap(q, move b)
    assert b.events.is_empty()
    std.hot.box_drop<Batch>(q)
}
```

### `src/wl/gen_tests.blood`

```blood
namespace bloodward.wl

test "decode attach" {
    let r = WlSurface.decode(1, [0, 3, (-4i64).to_u64()], [])?
    if r is .Attach { buffer, x, y } {
        assert buffer is .None
        assert x == 3 && y == -4
    } else { assert false }
}
test "decode rejects bad utf8" {
    let bad = try XdgToplevel.decode(2, [1], [0xffu8])
    assert bad.is_err()
}
```

## Appendix C: `tools/wlgen`

### `tools/wlgen/package.blood`

```blood
Package {
    name: "wlgen"
    toolchain: "0.0.30"
    entry: "wlgen.main"
    deps: [Dep { name: "xml", source: .Blood, caps: [] }]
}
```

### `tools/wlgen/generate.sh`

```sh
#!/bin/sh
# Regenerates src/wl/gen.blood; `--check` fails on drift.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
out=$here/../../src/wl/gen.blood
new=$(mktemp)
trap 'rm -f "$new"' EXIT
(cd "$here" && blood run wlgen.main -- "$new" \
	"$(pkg-config --variable=pkgdatadir wayland-scanner)/wayland.xml" \
	"$(pkg-config --variable=pkgdatadir wayland-protocols)/stable/xdg-shell/xdg-shell.xml")
if [ "${1-}" = --check ]; then cmp "$new" "$out"; else cp "$new" "$out"; fi
```

### `tools/wlgen/src/model.blood`

```blood
namespace wlgen

pub struct Arg { pub name: str, pub kind: u8, pub iface: str, pub nullable: bool }
pub struct Msg { pub name: str, pub since: u64, pub args: Vec<Arg> }
pub struct Entry { pub name: str, pub value: str }
pub struct Iface {
    pub name: str
    pub version: u64
    pub requests: Vec<Msg>
    pub events: Vec<Msg>
    pub entries: Vec<Entry>
}
pub struct BadProtocol { pub what: str }

/// wl_message signature letter for an `<arg type=...>`.
pub fn kind_of(t: str) -> u8 fails { BadProtocol } {
    match t {
        "int" => 'i',
        "uint" => 'u',
        "fixed" => 'f',
        "string" => 's',
        "object" => 'o',
        "new_id" => 'n',
        "array" => 'a',
        "fd" => 'h',
        _ => { fail BadProtocol { what: t.clone() } }
    }
}

priv fn attr(t: xml.Token, buf: [u8], name: str) -> str {
    match t.attr(buf, name) {
        .Some(a) => a.value(buf),
        .None => "",
    }
}

priv fn number(s: str, fallback: u64) -> u64 {
    if s.is_empty() { fallback } else { std.num.parse_u64(s) ?? fallback }
}

/// Appends every interface of one protocol XML document to `out`.
pub fn parse(src: [u8], mut out: Vec<Iface>) fails { xml.Error, BadProtocol } {
    let sc = xml.Scanner.new()
    sc.try_push(src)?
    sc.finish()
    let in_event = false
    let enum_name = ""
    while true {
        let step = sc.next()?
        let .Token { token } = step else { break }
        let buf = sc.buffer()
        if token.kind is .StartTag | .EmptyTag {
            let name = attr(token, buf, "name")
            if token.named(buf, "interface") {
                out.push(Iface { name, version: number(attr(token, buf, "version"), 1), requests: [], events: [], entries: [] })
            } else if token.named(buf, "request") || token.named(buf, "event") {
                in_event = token.named(buf, "event")
                let m = Msg { name, since: number(attr(token, buf, "since"), 1), args: [] }
                let i = out.len() - 1
                if in_event { out[i].events.push(move m) } else { out[i].requests.push(move m) }
            } else if token.named(buf, "arg") {
                let a = Arg {
                    name
                    kind: kind_of(attr(token, buf, "type"))?
                    iface: attr(token, buf, "interface")
                    nullable: attr(token, buf, "allow-null") == "true"
                }
                let i = out.len() - 1
                if in_event {
                    let j = out[i].events.len() - 1
                    out[i].events[j].args.push(move a)
                } else {
                    let j = out[i].requests.len() - 1
                    out[i].requests[j].args.push(move a)
                }
            } else if token.named(buf, "enum") {
                enum_name = name
            } else if token.named(buf, "entry") {
                let i = out.len() - 1
                out[i].entries.push(Entry { name: "${enum_name}_$name", value: attr(token, buf, "value") })
            }
        }
    }
}
```

### `tools/wlgen/src/emit.blood`

```blood
namespace wlgen

/// `xdg_toplevel` -> `XdgToplevel`.
pub fn pascal(s: str) -> str {
    let out = std.bytes.Bytes.new()
    let up = true
    for b in std.bytes.of_str(s) {
        if b == '_' {
            up = true
        } else {
            out.push_byte(if up && b >= 'a' && b <= 'z' { b - 32 } else { b })
            up = false
        }
    }
    out.to_str() ?? ""
}

pub fn upper(s: str) -> str {
    let out = std.bytes.Bytes.new()
    for b in std.bytes.of_str(s) { out.push_byte(if b >= 'a' && b <= 'z' { b - 32 } else { b }) }
    out.to_str() ?? ""
}

/// Argument names that are Blood keywords.
pub fn ident(s: str) -> str {
    match s {
        "region" | "test" | "recur" | "type" | "view" | "move" | "mut" | "enum" | "struct" | "service" | "layer" => "r#$s",
        _ => s.clone(),
    }
}

pub fn signature(m: Msg) -> str {
    let out = if m.since > 1 { "${m.since}" } else { "" }
    for a in m.args {
        if a.kind == 'n' && a.iface.is_empty() { out.push("su") }
        if a.nullable { out.push("?") }
        out.push_byte(a.kind & 127)
    }
    out
}

priv fn index_of(all: Vec<Iface>, name: str) -> i64 {
    for i in 0..all.len() { if all[i].name == name { return i.to_i64() } }
    -1
}

priv fn types(all: Vec<Iface>, m: Msg) -> str {
    let v: Vec<str> = []
    for a in m.args {
        if a.kind == 'n' && a.iface.is_empty() {
            v.push("-1")
            v.push("-1")
        }
        v.push("${index_of(all, a.iface)}")
    }
    std.text.join(v, ", ")
}

priv fn field_type(a: Arg) -> str {
    let base = match a.kind {
        'i' | 'f' | 'h' => "i32",
        'u' => "u32",
        's' => "str",
        'a' => "Vec<u8>",
        _ => if a.iface.is_empty() { "Res" } else { pascal(a.iface) },
    }
    if a.nullable { "Option<$base>" } else { base }
}

priv fn decode_arg(a: Arg, i: u64) -> str {
    match a.kind {
        'i' | 'f' | 'h' => "a[$i].to_i32()",
        'u' => "a[$i].to_u32()",
        's' => if a.nullable { "opt_text(a[$i], b)?" } else { "text(a[$i], b)?" },
        'a' => "blob(a[$i], b)",
        _ => {
            let t = if a.iface.is_empty() { "Res" } else { pascal(a.iface) }
            if a.nullable { "if a[$i] == 0 { .None } else { .Some($t { raw: a[$i] }) }" } else { "$t { raw: a[$i] }" }
        }
    }
}

priv fn encode_arg(a: Arg) -> str {
    let n = ident(a.name)
    match a.kind {
        'i' | 'f' | 'h' => "$n.to_i64().to_u64()",
        'u' => "$n.to_u64()",
        's' => if a.nullable { "put_opt_text(mut b, $n)" } else { "put_text(mut b, $n)" },
        'a' => "put_blob(mut b, $n)",
        _ => if a.nullable { "if $n is .Some(v) { v.raw } else { 0 }" } else { "$n.raw" },
    }
}

priv fn emit_request(mut o: std.bytes.Bytes, f: Iface) {
    let p = pascal(f.name)
    if f.requests.is_empty() { return }
    let owned = false
    for m in f.requests { for a in m.args { if a.kind == 's' || a.kind == 'a' { owned = true } } }
    if !owned { o.push_str("@derive(Copy)\n") }
    o.push_str("pub enum ${p}Request {\n")
    for m in f.requests {
        let fields: Vec<str> = [("${ident(a.name)}: ${field_type(a)}") for a in m.args]
        o.push_str(if fields.is_empty() { "    ${pascal(m.name)}\n" } else { "    ${pascal(m.name)} { ${std.text.join(fields, ", ")} }\n" })
    }
    o.push_str("}\n\npub fn $p.decode(op: u32, a: [u64], b: [u8]) -> ${p}Request fails { std.Malformed } {\n    match op {\n")
    for k in 0..f.requests.len() {
        let m = f.requests[k]
        let fields: Vec<str> = [("${ident(m.args[i].name)}: ${decode_arg(m.args[i], i)}") for i in 0..m.args.len()]
        let body = if fields.is_empty() { "${p}Request.${pascal(m.name)}" } else { "${p}Request.${pascal(m.name)} { ${std.text.join(fields, ", ")} }" }
        o.push_str("        $k => $body,\n")
    }
    o.push_str("        _ => { fail std.Malformed { at: op.to_u64() } }\n    }\n}\n\n")
}

priv fn emit_events(mut o: std.bytes.Bytes, f: Iface) {
    let p = pascal(f.name)
    for k in 0..f.events.len() {
        let m = f.events[k]
        let params = "me: $p"
        let blob = false
        for a in m.args {
            let ty = field_type(a)
            params.push(", ${ident(a.name)}: ${if a.kind == 'a' { "[u8]" } else { ty }}")
            if a.kind == 's' || a.kind == 'a' { blob = true }
        }
        let args: Vec<str> = [encode_arg(a) for a in m.args]
        o.push_str("pub fn $p.send_${m.name}($params) needs { Shim } {\n")
        if blob { o.push_str("    let b = std.bytes.Bytes.new()\n") }
        let bytes = if blob { "b.view_of()" } else { "[]" }
        o.push_str("    let args: [u64; ${args.len()}] = [${std.text.join(args, ", ")}]\n")
        o.push_str("    let _ = Shim.post(me.raw, $k, args, $bytes)\n}\n\n")
    }
}

/// Fds arrive owned. A request that is skipped or fails to decode must still close them.
priv fn emit_close_fds(mut o: std.bytes.Bytes, all: Vec<Iface>) {
    o.push_str("/// Closes the fds of a request nobody will decode.\npub fn close_fds(iface: u32, op: u32, a: [u64]) needs { std.os.Libc } {\n    match (iface, op) {\n")
    for i in 0..all.len() {
        for k in 0..all[i].requests.len() {
            for n in 0..all[i].requests[k].args.len() {
                if all[i].requests[k].args[n].kind == 'h' {
                    o.push_str("        ($i, $k) => std.os.close_quiet(std.os.from_raw(a[$n].to_i32())),\n")
                }
            }
        }
    }
    o.push_str("        _ => {}\n    }\n}\n\n")
}

pub fn emit(all: Vec<Iface>) -> str {
    let o = std.bytes.Bytes.with_capacity(262144)
    o.push_str("// Generated by tools/wlgen. Do not edit.\nnamespace bloodward.wl\n\n")
    for i in 0..all.len() { o.push_str("pub const ${upper(all[i].name)}: u32 = $i\n") }
    o.push_str("\n/// Publishes every wl_interface to the shim. Call once, before any global.\npub fn register() needs { Shim } {\n    let _ = Shim.proto(${all.len()})\n")
    for i in 0..all.len() {
        let f = all[i]
        o.push_str("    Shim.iface($i, c\"${f.name}\", ${f.version}, ${f.requests.len()}, ${f.events.len()})\n")
        let k: u64 = 0
        for m in f.requests {
            o.push_str("    Shim.msg($i, $k, c\"${m.name}\", c\"${signature(m)}\", [${types(all, m)}])\n")
            k += 1
        }
        for m in f.events {
            o.push_str("    Shim.msg($i, $k, c\"${m.name}\", c\"${signature(m)}\", [${types(all, m)}])\n")
            k += 1
        }
    }
    o.push_str("}\n\n")
    emit_close_fds(mut o, all)
    for f in all {
        o.push_str("@derive(Copy, Eq, Hash, Show)\npub struct ${pascal(f.name)} { pub raw: u64 }\n")
        for e in f.entries { o.push_str("pub const ${upper(f.name)}_${upper(e.name)}: u32 = ${e.value}\n") }
        o.push_str("\n")
        emit_request(mut o, f)
        emit_events(mut o, f)
    }
    o.to_str() ?? ""
}
```

### `tools/wlgen/src/main.blood`

```blood
namespace wlgen

/// wlgen OUT.blood PROTOCOL.xml...
pub fn main() -> u8 {
    provide { std.sys.Host } {
        let args = std.os.args()
        if args.len() < 2 {
            std.sys.Stdio.eprintln("usage: wlgen OUT.blood PROTOCOL.xml...")
            return 2
        }
        let all: Vec<Iface> = []
        for i in 1..args.len() {
            try { parse(std.sys.Fs.read(args[i])?, mut all)? } catch {
                std.sys.IoError { path, .. } => { std.sys.Stdio.eprintln("wlgen: cannot read $path"); return 1 }
                BadProtocol { what } => { std.sys.Stdio.eprintln("wlgen: ${args[i]}: bad arg type $what"); return 1 }
                _ => { std.sys.Stdio.eprintln("wlgen: ${args[i]}: malformed XML"); return 1 }
            }
        }
        try { std.sys.write_text(args[0], emit(all))?; 0 } catch {
            std.sys.IoError { path, .. } => { std.sys.Stdio.eprintln("wlgen: cannot write $path"); 1 }
        }
    }
}
```

### `tools/wlgen/src/emit_tests.blood`

```blood
namespace wlgen

test "signature carries since, nullability and order" {
    let src = "<protocol name='p'><interface name='a_b' version='2'><request name='r' since='2'><arg name='id' type='new_id' interface='a_b'/><arg name='s' type='string' allow-null='true'/></request></interface></protocol>"
    let all: Vec<Iface> = []
    parse(std.bytes.of_str(src), mut all)?
    assert signature(all[0].requests[0]) == "2n?s"
    assert pascal("a_b") == "AB"
    assert emit(all).contains("Shim.msg(0, 0, c\"r\", c\"2n?s\", [0, -1])")
}
```
