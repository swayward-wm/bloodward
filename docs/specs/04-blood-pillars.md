# 04 — Blood 0.0.30 verification and safety pillars

Companion to [DESIGN](../DESIGN.md), [02 — tree, commands, IPC](02-tree-cmd-ipc.md)
and [03 — hardware and protocols](03-hw-protocols.md). The poll loop is still the
only state writer. Its Blood transition functions accept decoded events and
produce decisions; the boundary applies effects and supplies their results as
new events. Models, tape tests, and benchmarks drive the same transition seams
without libwayland, XCB, DRM, or a display server. Keep the simple reducers:
no runtime verification engine, generic effect interpreter, or second scene tree.

The production target stays ~25–35k handwritten LOC, with a 35k ceiling and
≤400 C shim lines. Track test LOC separately as in 02. Four finite models,
three generators, and one simulated loop replace per-permutation unit tests;
the test budget below counts handwritten model and driver code, not production
LOC and not a coverage quota. Keep small fixtures for observable Sway semantics, the
existing `sway-ipc-oracle` corpus and i3 suite, and real headless/TTY smoke tests.
No toy proof substitutes for a wire or display conformance check.

## 1. `pkg/verify`: exhaust the small transition graphs

Put `verify` in `test_deps` (`blood pkg add verify --test`), not the compositor
binary. `plan-synth` will reconcile DESIGN's core-only dependency rule and
02's no-property-test-dependency rule: `verify` is the `--test`-only exception,
not a production package dependency. Model states are compact, owned, exact `Eq` + `Hash` observations, with
finite logical identities, time classes and serial relations, never raw handles.
Implement `verify.Model<S,A>` (`init`, `actions`, `step`, `check`) and
`verify.Named<A>` for readable traces. Start with exact breadth-first search:
`verify.spec<M,S,A>(model).try_explore(options)` plus
`found.verdict.assert_proved()`, or `sp.explore(options)`. Log the graph size
and elapsed test time in CI; start with a 20k-state tripwire per small graph,
then split by feature rather than silently accepting a bound. `.Bounded` and
`.Unknown` are not passes; `.Sampled` is not exhaustive. A completed graph
covers only the model and listed action alphabet, not arbitrary compositor
state. Do not start with symmetry folding or assume it proves liveness.

For each graph include a known-bad transition and require that the intended
invariant catches it, not just any failure. Check that required states/edges
are reached (e.g. `ReachTracker` or explicit graph assertions); do not use an
empty action set to hide a missing production path. After the graph passes,
use `sp.refine_out(space, sut, options, project, check_out)` with a pure
`Sut` implementing `Snapshot` when steps have observable outputs. Project the
observed implementation state to model state; `check_out: (S, A, T) -> bool`
checks the ordered output from that step. Keep `max_stutter` at zero for
one-event/one-step reducers. Use `sp.conform(space, sut, .{})` for state-only
projections or replay traces and compare state **and** ordered outputs where a
snapshot adapter is impractical. Keep model legality and checks independent of
production predicates. The toy probe below verifies the exploration interface,
not these four production models.

| Model / first landing | Finite state and action alphabet | Invariants / mutation to catch |
|---|---|---|
| **Configure/ack/commit barrier** (02 § Transactions, 1C → Phase 4) | Two views, current/immutable in-flight/coalesced next epochs, per-view pin, visibility, and logical clock before/at deadline. Begin/promote, queue edits, ack/commit, duplicate/stale notifications, destroy/unmap, timeout, apply. Phase 1–2 xdg waiters use a serial relation (current/old/other); Phase 4 adds a geometry readiness kind (matching/nonmatching committed `(x, y, w, h)`) with no configure serial. Cover mixed xdg/Xwayland waiters, configured-nonvisible views, and position-only edits. | Visible xdg resize waits for a commit consuming the matching ack, not the ack itself; xdg position-only edits do not wait. Visible Xwayland views wait even on position-only changes at X11 integer precision and become ready on matching geometry (`sway/desktop/xwayland.c`, `transaction.c`). A matching readiness event or view destruction clears only that view's waiter, once. Clearing on destroy is an intentional deviation from pinned Sway (02 § Transactions). Apply atomically once at zero waiters or the 200 ms timeout; pins survive until apply/release; queued edits cannot overwrite the frozen epoch. Kill an ack-as-commit mutation. |
| **Session lock** (03 § Desktop protocols, `p3-proto-desktop`) | Two outputs, two clients, `Unlocked` / arming / locked / abandoned; per-output hotplug, configure/ack/correct buffer, submitted vs presented content, pending normal flip, capture/input outcomes, and active vs inactive seat. Exercise competing request, flip, disconnect, `unlock_and_destroy` during arming and after `locked`, unplug/replug, VT switch away/back, and wrong-size or stale commit. | Stop new normal submissions and normal input/capture on accept. Delay `locked` until each enabled output has confirmed coverage or is disabled and no old normal flip can reappear: intentionally stricter than pinned `sway/lock.c:301` (03 § Desktop protocols). During arming `unlock_and_destroy` raises `invalid_unlock` and cannot unlock; any resulting owner loss takes the abandoned path. No page flip confirms coverage while inactive; on reactivation re-establish coverage with usable active-seat presentation evidence or keep the output disabled. After `locked`, no normal desktop composition, scanout, or capture, including on hotplug. With unauthorized owner loss, remove dead surfaces and present solid red `#FF0000`, keeping normal input blocked until a legitimate replacement owner unlocks. Kill early `locked` and disconnect-as-unlock mutants. |
| **Xwayland pairing** (03 §3.2, `p4-xwayland-core`) | Two windows and surfaces, one reused identity, two serials, one Xwayland connection epoch plus restart. Preserve each socket's order while enumerating cross-socket interleavings of X create/map/unmap/destroy and `WL_SURFACE_SERIAL`/`WL_SURFACE_ID` with Wayland create/set-serial/commit/destroy; include both pending halves and buffered-before-pair. | At most one compatible live partner per endpoint in the active Xwayland client/epoch. On `XCB_UNMAP_NOTIFY` dissociate and clear the window's pending serial/ID, even if it never paired; do the same on `XCB_DESTROY_NOTIFY`. Wayland destruction drops its pending serial and any association. Delayed internal callbacks cannot resurrect a destroyed generation. An already-buffered, map-eligible surface maps immediately on pairing. Kill missing pending cleanup and ignore-existing-buffer mutants. |
| **Container tree** (02 § Tree rules, 1A skeleton → 2A) | Explore the named feature-pair graphs below, not their product. | No cycles or duplicate owners; attached nodes have matching parent/workspace backlinks and are reachable exactly once from enabled outputs, the hidden scratch queue, or `root->fallback_output`. Shown scratch entries stay queue members but are structurally owned by their workspace and serialized there only. Live seat history derives ordered direct-child focus lists **except** `__i3_scratch`, whose `focus` lists every scratch queue ID in reverse order, including shown entries. Selecting a group/workspace preserves inactive descendant focus. Fullscreen scope matches placement; no stale fullscreen owner, mark or IPC ID backlink. Kill ancestor-reparent and stale-focus mutants. |

Legacy `WL_SURFACE_ID` looks up the current object on the Xwayland client:
if the `wl_surface` exists, pair immediately, including after numeric ID reuse;
otherwise record the pending ID and consume it on that client's surface creation.
This follows 03 §3.2 and wlroots `xwm_handle_surface_id_message`. Test unmap then
remap with a new pairing message and ID reuse both before and after surface
creation. `xwm_handle_unmap_notify` calls `xwayland_surface_dissociate`; a raw
legacy ID has no generation, unlike generation-checked compositor callbacks.
Prefer serial pairing, but do not reject the live legacy pairing as ambiguous.

Use `sp.liveness(space, options)` on the complete exact graph with a
`verify.Temporal` implementation. Check `LeadsTo` for deadline reached → epoch
applied and abandoned → red presented or output disabled, with fairness only
for modeled compositor scheduling (e.g. an enabled loop turn eventually runs).
Do not assume client response, VT reactivation, or hardware success. Check at
the step boundary that the deadline plus a loop turn applies, and that the next
usable presentation opportunity after owner death shows red. If presentation
isn't usable, keep the output disabled or fail closed, never restore the desktop.
A software label does not prove KMS coverage; test that boundary separately.

### Tree feature-pair graphs

Use fixed fixture identities and derive backlinks and IPC projections rather
than storing independent copies in the graph. Check the real projected
backlinks and output against the model. Use ordered subsets of at most three
eligible history IDs per seat (1 + 3 + 6 + 6 = 16), including the empty list;
the selected node is the head when the list is nonempty. Bounds below are
conservative products of the listed fields, not measured reachable counts.
Mutations must fit the same encodings. Don't truncate production history to
fit a graph: restrict the fixture and action alphabet, and split again if a
required edge needs more IDs. Require reachability of each named interaction.

| Graph | Fixed fixture and finite domains | Upper bound |
|---|---|---:|
| **Reparent × lifecycle** (1A skeleton, extend in 2A) | One workspace; two groups and one leaf, independently absent, parked/detached, or attached to the workspace or either group (5 owner choices each; illegal cycles excluded from the good graph). Use fixture sibling order or that order with a designated adjacent pair swapped (2 orders), and 3 generation stages for the recycled leaf (initial, retired, replacement; keep the old key for stale operations). One seat with 4 selections (none or one of the three nodes); history permutations are covered by the focus graph. Exercise map/unmap, attach/detach, split/reap, swap, stale-ID lookup and mark removal (one optional fixed mark on the leaf, 2 states). | 5³ × 2 × 3 × 4 × 2 = 6,000 |
| **Parent focus × seat isolation** (2A) | One fixed workspace/group with two leaves; 16 histories over group and leaves per seat, two seats, and 2 leaf orders. Interleave leaf/parent selection, return to a leaf, and sibling swap; selecting the parent or changing the other seat must not erase descendant history. | 16² × 2 = 512 |
| **Scratch visibility × fullscreen scope** (2A) | Two fixed enabled workspace/output pairs; two scratch roots each hidden or shown on either workspace (3² placements), 2 queue orders, 2 relative workspace orders if co-located, one seat with 16 histories over the roots and one ordinary focus target. Each scratch root has 3 modes (off/workspace/global); reject conflicting owners, deriving the scope backlink from placement/mode. Exercise hide/show, queue rotation, fullscreen enable/replace/disable and the IPC projection including shown roots in scratch `focus`. | 3² × 2 × 2 × 16 × 3² = 5,184 |
| **Output evacuation × sticky floating** (2A) | Two outputs, each disabled, absent, or enabled with active workspace A/B/none (5 choices each). Two workspace slots each on output A, B, `root->fallback_output`, or absent (4²); fixed order and output priorities. One floating root belongs to either workspace (2), sticky off/on (2); one seat has at most 4 selections (none, either workspace or the floating root), with history permutations covered separately. On workspace switch the sticky root follows the active workspace on its own output, not global focus. Disable/unplug moves saved workspaces to a surviving output or fallback; exercise moving a sticky-only workspace's root to the survivor's active workspace and retiring the empty source. Replug/re-enable restores workspaces by output priority; require last-output loss then first-output return. Check fallback reachability and `GET_MARKS` traversal separately from enabled-output/hidden-scratch traversal. Keep the sticky+fullscreen oracle case in 02. | 5² × 4² × 2 × 2 × 4 = 6,400 |

### What the drivers replace

Initial target: **1,000 handwritten LOC** including shared test glue. Retire
only overlapping pure checks; keep the narrow boundary and oracle cases below.

| Driver | LOC | Existing planned pure checks to replace or shrink |
|---|---:|---|
| Transaction barrier | 100 | Replace 02 1C `-k transaction`'s per-case snapshot-immutability waits, duplicate/stale serial, timeout and close scripts; keep layout bounds/rounding and `title_geometry`. |
| Session lock | 120 | Consolidate the pure lock cases in 03 `p3-proto-desktop`'s `blood test`: competing request, stale/incorrect configure-buffer, coverage before `locked`, crash-red and unlock ordering. Keep live `swaylock` and the non-lock protocol tests. |
| Xwayland pairing | 100 | Replace 03 `p4-xwayland-core`'s out-of-order `WL_SURFACE_SERIAL` and `WL_SURFACE_ID` unit-test matrix. Keep native X11 launch and i3 integration. |
| Tree graphs | 240 | Replace 02 1A/2A `tree_invariants` randomized attach/move/swap/hide/unmap assertions (acyclicity, reachability, owner/mark/ID, focus, scratch/fullscreen); share fixture/projection across the four graphs. Keep a focused SlotMap live-list/generation-retirement contract check and the layout/oracle fixtures. |
| Lexer/parser tape | 85 | Shrink 02 2B seeded `-k command` lexer combinations of quotes, delimiters, escaped dollars, color and partial success. Keep the Sway goldens and native include resolution/cycle tests. |
| IPC framer tape | 70 | Replace 02 1B seeded `ipc_frame` every-header/body-split and randomized-chunk loops; keep exact header bytes and native write-cursor/request-event-order cases (02 2C). |
| Criteria tape | 65 | Replace the pure 02 2B seeded `command` criteria no-match and selector-order permutations; keep native/oracle acceptance cases. |
| Simulated loop | 130 | Consolidate the explicit simulated-time part of 02's transaction tests and cross-source ready/deadline order checks; keep real headless/TTY and VT-switch smoke tests. |
| Shared assertions/projections and runner glue | 90 | Reuse the adapters across graphs and generators; no runtime support. |

## 2. Linear types: one owner for every release obligation

Wrap owned resources in private-field `linear struct`s. Build them only at
successful adoption; take a read borrow for FFI use, and destructure `move`
inside the release or transfer wrapper. A copying key, raw callback value, or
numeric fd is **not** ownership. A `move` parameter alone doesn't implement a
release. `std.os.Fd` is already `linear` in 0.0.30: wrap it inside `DmaBufFd`
or `ShmPoolFd` to encode domain obligations and delegate close to
`std.os.close`, not a duplicate raw-fd close path. Use one owner and one
explicit sink per lifecycle:

| Owner | Acquire → consume |
|---|---|
| `DmaBufFd` | One owned received/duplicated plane fd; borrow for EGL import, close on success or failure once no longer needed, or transfer only to an API documented to take ownership. Do not wrap the same fd twice when planes share it. |
| `EglImage` | Successful import → destroy on the right EGL display after the renderer's last use. Separately arrange `wl_buffer.release` and retire textures/saved buffers; image destruction does not emit a protocol release. |
| `DrmPageFlip` | Successful submit → one completion or teardown after scanout/driver ownership is accounted for. Holds the pending scanout release obligations, keyed by output generation and submission identity. Failed submit consumes the pre-submit buffer guards; an old completion never releases a replacement flip. |
| `PendingTxnToken` | Promote an immutable transaction with its pins → apply and release once (including timeout), or explicit shutdown cancellation and release. Waiter destruction is not transaction cancellation. |
| `WlResourceHandle` | One compositor-side destroy-or-invalidate obligation; compositor-initiated destroy consumes it, library/client-initiated destroy invalidates it without calling `wl_resource_destroy` again. Unowned protocol references are generation-checked IDs. |
| `ShmPoolFd` | Adopt the received fd once; close after successful mapping if no longer needed, or close on failure. The mapping has a separate lifetime and remains usable while its buffers need it. |

Use `defer release(move owner)` for a scoped owner with no success transfer.
Use `errdefer` for infallible rollback after acquisition when success moves
ownership into a return or persistent slot. Register immediately; release in
reverse acquisition order, and cover every structured exit. Design cleanup
adapters to capture/report errors locally so a failing defer doesn't cancel a
linear return. Traps skip defers; never treat a trap as a recoverable error or
rely on Blood cleanup to blank a display after process death.

Persist one linear `Option` for the single in-flight transaction or flip per
output. For multiple owners use `Vec.new_linear` + `push_linear`/`pop_linear`
and `Vec.drain_with`, or `std.SlotMap<T>` with `insert`/`remove` and teardown
via `into_values()` then `Vec.drain_with`. Draining individual slots does not
turn the container into `Discard`, even when it is empty. Avoid moving from an
index; destructive convenience methods such as `SlotMap.clear` require
`Discard`. `std.SlotMap` supersedes the claim that Blood has no
`std.slot_map` and therefore needs a 200-LOC in-tree replacement. `plan-synth`
will update DESIGN and 02 to use `std.SlotMap` as the baseline and keep tree
traversal order in explicit lists. Check 02's exhaustion and tombstone/stale-key
contract before adopting it for tree storage: `remove` swap-removes dense
values and `insert` traps on slot exhaustion. Specify any required preflight
or actual behavioral gap before retaining custom storage; do not ship two
maps in the tree.

At `shim.c`, pass POD records with checked-generation lookup keys, not Blood
owners or borrowed views retained across the call. Keep the synchronous
`new_id` creation exception in 03: C owns the raw resource until adoption or
C-side rollback, and reports creation before later events. For a move across
FFI, distinguish rejection (Blood still owns it) from acceptance (the release
obligation has crossed), and invalidate keys when the external side destroys
an object. Do not dereference a queued raw pointer after async destruction or
silently drop any callback that carries a release obligation. Linear checking
covers Blood control flow, not library callback order, GPU fences or kernel
scanout; native fault-path and live tests still exercise those.

## 3. Refinements, BIR checks, and budgets: three different gates

* At ingress use checked constructors for bounded sizes and indices. `Rect`
  has non-negative `w`/`h` and capped dimensions; logical `x`/`y` may be
  negative on outputs left/above the origin. Check `x + w`/`y + h` in wider
  arithmetic before narrowing or clipping to non-negative framebuffer
  coordinates. Scalar refinements don't establish relational geometry; keep
  those checks in the `Rect` constructor and revalidate transformed values.
* `type RingIndex = u64 where self < 3` means indices `0, 1, 2` (`0..3`, not
  `0..=3`). Buffer **age** `1..=3` is a different domain; zero/too-old age
  takes the full-damage path in 03. Keep the three-frame history fixed-size
  and the live rect count bounded by 16 (coalesce on overflow). Validate once
  at the boundary; for a hot kernel use a constant-size loop, borrowed
  iteration, or a dominating length check the BIR tool can actually see.
  A refinement can protect the API without discharging the associated check.
* Require no remaining bounds checks in the named inner damage/tree-walk
  kernels after inspection with `blood profile <file> --prove`. Audit by
  definition and operation (`Index`/`BufGet`), not aggregate percentage or
  exit code. A body missing from the report is not proved; a dynamic tree
  lookup with an unproved check keeps it outside the inner kernel, or keeps
  the check and records the exception. Don't introduce unsafe indexing to
  meet a metric. `--static` (qualified entry) and optimized assembly/profile
  are separate diagnostics; BIR is not a statement about LLVM's final code.
* Exercise named private test wrappers with `@budget(max_heap_allocs: 0,
  max_buffer_copies: 0)` on preallocated tree/layout, lexer/parser and IPC
  framing/serialization paths. Warm/setup outside the wrapper. Select a
  measured step cap only for a bounded workload; allocating/error paths
  need an explicit nonzero cap or a separate wrapper. `@budget` is a runtime
  trap in functions and blocks inlining; it is not a compile-time resource
  proof, a bound on stock C library allocations, or a time benchmark. Keep
  the distinct allocation, static, and `blood bench` gates in 03 §4.

## 4. Tape fuzzing and deterministic event-loop simulation

Use three tape-driven test roots, each invoking production pure kernels:

- **Config/command lexer + parser:** generate grammar fragments (quotes,
  escapes, separators, variables, criteria and blocks) and arbitrary bytes.
  Check token spans, termination and documented errors/partial success;
  compare shared acceptance/AST behavior between command and config contexts
  where the grammar agrees. Include a small independent golden set for Sway's
  quirks; test include order, read failures and cycles with native MemFs.
- **`SWAYSOCK` framer:** generate native-endian frames, fragmented/pipelined
  delivery, truncated EOF, bad magic, unknown type, and an oversized declared
  length without generating an oversized allocation. Compare frame sequence,
  consumed offsets, reply order and close/drain decisions against a simple
  whole-buffer reference and schedules of chunks. Preserve 02's caps, silent
  draining and no resync semantics. Verify live client isolation separately.
- **Criteria matcher:** generate bounded trees and metadata, ordered selector
  lists and small regex patterns. Check selected stable IDs and order, including
  absent metadata, focused identity, no matches, urgency ties, and hidden views,
  against a slow reference for the supported generated subset. Put host/FFI
  differential cases in the native/oracle lane, not in the VM tape root.

Discover with `blood test --engine vm -k NAME --fuzz 200` (longer timed search
opt-in). Reproduce by `--seed N` or standalone `--replay TOKEN`, not by
combining either with `--fuzz`. The runner persists a counterexample and a
later `--fuzz` run replays it before searching; if it still fails, the run can
stop with zero fresh search or shrink probes. In CI record whether the run
replayed or searched and publish the reduced token (with test revision and
runner version). A warm job is useful for regression detection, not evidence
of fresh exploration; use fresh package state to measure discovery/shrinking.
The tape records choices, not arbitrary raw socket bytes; keep draw order
stable when practical. If a generator changes,
recheck the reduced witness and preserve a minimal semantic regression fixture
rather than assuming old tokens remain meaningful. Use an explicit tape tag and
separate VM lane from 02's native gate; do not force host effects into taped
VM tests. `bt1_` runner tokens, `pkg/verify` replay formats, and simulated
service RNG draws are separate mechanisms.

Run the native loop simulator with `std.sim` virtual clock and synthetic
ready events (Wayland commit, XCB arrival, flip completion, IPC read/write,
output removal). One scenario supplies ordered `(time, event)` entries,
advances virtual time, drains one loop turn, and records semantic outputs.
Exercise simultaneous ready/deadline orders, multiple edits during one flight,
late/duplicate events, and idle with no spurious wakeups. Pair with a pure
scripted/tape event sequence over the reducer so interleavings can shrink.
`std.sim` can supply simulated `Clock`, `Poll`, `Net`, `Random`, etc.; it
cannot schedule arbitrary C callbacks or emulate KMS/libwayland. The shim
and real backend stay in live verification. Use `std.sys.MemFs` in a
separate layer for isolated config trees and `SimFs`/`SimDisk` only if a
persistence crash contract warrants it. No real sleeps, process startup,
or disk in the deterministic timing suite.

## 5. Binary boundaries: fixed protocol bytes are not `bind.Pack`

**Do not use derived `bind.Pack` for `SWAYSOCK`.** The existing protocol is
exactly six magic bytes (`i3-ipc`), a native-endian `u32` at offset 6, and a
native-endian `u32` at offset 10. The default Blood scalar encoding is
canonical ULEB128, not native endian or fixed width. No C-layout/packed-pointer
cast and no custom `Pack` implementation just to recreate the framer.

Use a single small `src/ipc/frame.blood` header codec: `std.bytes.Reader.take(6)`
borrowed magic (compare all six bytes), then `u32_le()` twice on supported
little-endian Linux targets; use the explicit BE equivalent if a big-endian
native peer target is added. Emit using `Bytes.push_bytes` and matching
`push_u32_le`/`push_u32_be`, not one write per field. Decode only when 14 bytes
are present and check the length before materializing a body. Hand off borrowed
payloads only for synchronous use; queue owned bytes or ranges into an owned
buffer, never a long-lived view across append/consume. Reader avoids hand
shifting/slicing; its scalar loads are alignment-independent. It does not
make receiving, transmitting, or queueing payloads zero-copy.

Likewise, generated Wayland bindings/libwayland and XCB own their wire codecs;
use explicit fixed-width readers for any genuinely raw helper, with its
protocol's endian, alignment, padding, and length rules. Use `bind.Pack` only
where bloodward owns both ends of an **internal** canonical format (e.g. a
future versioned trace record). No new internal binary protocol is required.
Bound inputs via `bind.reader`/`reader_with_limit`, treat `Malformed` as fatal
to that cursor, and use `bind.finished` to reject trailing bytes in exact
records. `Pack.unpack` takes borrowed input, but this is not a zero-copy record
view: owned byte buffers copy; `pack` appends to an owned buffer.

## Evidence — scratch probes on pinned 0.0.30

Ran from the planning worktree via `nix develop -c bash`, then executed the
commands below in `/home/martintrojer/hacking/swayward-wm/scratch/pillars-probe`.
Host `x86_64`, `blood --version`: `blood 0.0.30 (#b47e811c, store vintage
#0a10e4f8)`. Scratch only, no package inputs added to bloodward. Read
`blood guide testing`, `ownership`, `effects`, `perf`, `language`, and `bytes`.
These probes test tool behavior, not production implementations or throughput.
The final uncached native positive run selected all eight probes below and
passed 8/8; negative probes were run separately and expected to fail.

1. **Model checker.** `blood new --lib .`; `blood pkg add verify`,
   `blood pkg remove verify`, `blood pkg add verify --test`: installed
   `verify 0.1.0 (c28f09053cb2)` and worked as a test-only dependency.
   In `model_tests.blood`, `@derive(Copy, Eq, Hash)` on a state with `acked`,
   `ready` bitmasks and `applied: bool`; actions `Ack(bit)`, `Commit(bit)`,
   `Apply`. Enumerate Ack then Commit for each of six independent waiters;
   enable Apply only at `ready == 63`. `step` returns `.Some(updated_state)`;
   `check` pushes `verify.FailureId.invariant("apply", .Custom("applied before
   commit"))` if applied too early. The impl **omits** `from {}` on `step`
   even though the trait declares it (repeating it is a syntax error).
   `BLOOD_NO_VERDICT_CACHE=1 blood test --engine native -k 'barrier good' --slowest 1`
   passed, asserting `.Proved { stats: .Graph }` with 730 states, 2,917 edges,
   max depth 13; runner reported 1 ms for the test body, not compile time.
   `blood test --engine native -k 'barrier bound' -k 'barrier mutant' --json`
   exited 1: `{ max_states: .Some(10) }` gave `bounded at 10 states, 9 edges,
   depth 2 (max states)`; permitting Apply when only `acked == 63` gave
   `violated explore apply custom:applied before commit ... after 7 steps`.
   The mutant test verified a `.Violated` / `.Trace` witness, length 7, first
   `.Ack(1)`, last `.Apply`, before intentionally demanding `.Proved`.
   The assertion prints the failure ID and length, not the complete trace;
   inspect the typed witness to render/replay steps. No timeout/destruction
   in this probe. Package source documents BFS and caps symmetry validation
   at 32,768 concrete states; folding was not exercised.
2. **Linear ownership.** `blood check` passed the positive package;
   `blood test --engine native -k linear` ran two tests, both passed.
   `linear struct Token { n: u64 }`, `fn close(move t: Token, mut log: Vec<u64>)`
   consumes via `let Token { n } = move t` and appends `n`. With deferred
   token 1 and error-deferred token 2, explicit close of 2 on success and
   `fail Aborted {}` on error both yielded `[2, 1]`. Another test stored,
   drained and removed tokens via linear Vec/SlotMap APIs, checked that a
   removed key was stale, and drained the remaining live token via
   `Vec.drain_with(m.into_values()) { move t => close(move t, mut log) }`.
   `blood show --sig std.SlotMap` and `blood show --docs std.SlotMap.into_values`
   confirmed the type and teardown API. Negative `blood check --json` (exit
   1): returning `dropped.n` from a function that creates but never consumes
   `let dropped = Token { n: 42 }` produced `linear_not_consumed`; calling
   `m.clear()` on `std.SlotMap<Token>` produced `type_argument` (requires
   `Discard`). Leaving the map itself unconsumed was also rejected.
3. **BIR and budgets.** `blood build proof.blood -o proof; ./proof` built
   and returned the expected checksum exit 13; the program explicitly checked
   `RingIndex.check(1u64)` succeeds and `.check(3u64)` returns `.None`.
   `blood profile proof.blood --prove` exited 0: indexing `[u64; 3]` with a
   `RingIndex` parameter or unrestricted `u64` was `CHECKED`; adding
   `if i < 3 { a[i] } else { 0 }` yielded `PROVED Index`, as did
   `for i in 0..3 { total = total + a[i] }` (`[LOOP] PROVED Index`, but
   accumulator overflow still `CHECKED`). Report: 3 proved, 9 checked,
   no checked body for 1 of 8 definitions. `blood profile proof.blood --prove
   --static --json` refused (exit 2; BIR mode only). `blood test --engine native
   -k budget --json`: one guard passed (`@budget(max_steps: 100,
   max_heap_allocs: 0, max_buffer_copies: 0)` around `n + 1`); the mutation
   (`@budget(max_heap_allocs: 0)` around `Vec.new<u64>(); v.push(n); v[0]`)
   compiled and trapped `heap_budget_exceeded` at `push` (overall exit 1).
4. **Fuzz and simulation.** `test "fuzz tape" (seed: u64, mut t: std.Tape)`
   drew `x = t.pick(100)`, `y = t.pick(100)` and asserted `x + y < 10`.
   `blood test --engine vm -k 'fuzz tape' --fuzz 40 --shrink-probes 256 --json`
   in a fresh package failed as intended (exit 1), shrinking seed 0's
   `(35,0)` to `(10,0)` in 34/256 probes. Repeating the same command in the
   same package failed on the saved `(10,0)` in one case with zero shrink
   probes and no new reduced token. `blood test -k 'fuzz tape' --seed 2 --json`
   failed with `(10,26)` reduced to `(0,10)` in 34 probes.
   `blood test --replay 'bt1_23_pillars_probe.fuzz tape_2_0_10' --json`
   reproduced `assertion_failed: 10 >= 10` (exit 1). `blood test -k 'fuzz
   tape' --fuzz 40 --seed 17 --json` rejected mixed case sources (2).
   `blood test --engine native -k 'sim clock' -k 'memfs isolated'` passed both:
   `provide { std.sim.SimTapeStore, std.sim.SimClockStore, std.sim.SimNetStore,
   std.sim.SimDisk, std.sim.SimEnvStore, std.sim.SimHost }` then
   `std.sim.Env.seed(17)` and `std.sim.Env.advance(std.time.millis(5))`
   advanced `std.sys.Clock.now()` exactly 5,000,000 ns. Separately one
   `provide { std.sys.MemFs }` round-tripped `/event`; a fresh scope did
   not see it. `blood test --engine vm -k 'sim clock' --json` refused with
   `host effects require native execution` (2). Virtual clock and FS were
   exercised; simulated sockets, poll and disk cut sweeps were not.
5. **Exact header.** `blood test --engine native -k ipc --json` passed two
   tests. `@derive(bind.Pack) struct HeaderTail { len: u32, kind: u32 }` with
   `len: 300, kind: 1`, `.pack(mut out)` into `std.buf.new<u8>()` after the
   magic, emitted 9 bytes total (`69 33 2d 69 70 63 ac 02 01`) and round-tripped
   by `bind.reader(out.view_of())?`, `r.at = 6`,
   `HeaderTail.unpack(out.view_of(), mut r)?`. Python's native-endian
   `b"i3-ipc" + struct.pack("=II", 300, 1)` yielded the actual 14 bytes
   `69 33 2d 69 70 63 2c 01 00 00 01 00 00 00`. On that input `Pack.unpack`
   decoded `(44,1)` and stopped at offset 8; it had not parsed the header.
   On a `src[1..15]` slice (deliberately odd field offsets from the backing
   array), `Reader.take(6)` + two `Reader.u32_le()` read `(300,1)` with zero
   bytes left under `@budget(max_heap_allocs: 0, max_buffer_copies: 0)`.
   `Bytes.with_capacity(14)` + `push_bytes` and two `push_u32_le` calls
   reproduced the native fixture byte for byte. `blood show std.bytes.load_u32_le` documents any alignment; `blood show
   std.bytes.Reader.take` shows the borrowed slice; `blood show
   bind.unpack_u8_buf` shows allocation and `copy_from_slice` for nonempty
   owned byte fields. The probe is not a big-endian test or an allocation
   guarantee for arbitrary `Pack` implementations.
