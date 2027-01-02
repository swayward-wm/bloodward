# 02 — Sway tree, commands, and IPC (Phases 1–2)

Implement the native Sway 1.12 headless session, not a translation layer. The
compositor is the system under test; oracle captures are the contract, not input
files for the compositor. No Xwayland, DRM renderer, or additional protocols in
this unit. Phase 1 boots with the actual adapter config and maps a real window;
Phase 2 closes the Wayland corpus gaps. Source anchors are checkout-relative:
`sway/` and `common/` refer to `~/hacking/sway`; `swayward/src/` and `oracle/`
are relative to `~/hacking/swayward-wm`. For ambiguous behavior use the oracle's
Sway pin (`88869399f421d9180dd8b6ed0b5a1f4a3585d252`), not the tip of the local
Sway checkout.

## State and ownership

The poll loop is the only writer. Drain Wayland callbacks (raw queue, no WM
logic), commands, timers and output/input changes through the same state owner.
The command layer resolves selectors to typed IDs and invokes tree operations;
the tree returns ordered semantic changes and dirty nodes; IPC and Wayland turn
those into the respective wire messages. Serialize event snapshots **at the
mutation**, not by keeping a live ID until the socket becomes writable. Store
only owned bytes on socket queues. Clock, Pango, process, Wayland and filesystem
calls stay at the boundary; tree and protocol projection receive facts, not host
services.

### `src/tree/slot_map.blood` (200 LOC target, 250 cap)

`SlotMap<K,V>` uses one flat `Vec` of entries. Each entry has a nonzero `u32`
generation and exactly one state: `Occupied(V)`, `Free(next_index)` or `Retired`.
Index is `u32`; reserve `u32::MAX` as the free-list end. `K` is a typed key
constructed from `(index,generation)` via a private key conversion contract;
container, workspace, output and client keys are not interchangeable. Do not
store references into a vector across mutations or call-outs. Implement:

- `insert`: pop free-list head or append (generation 1), error on index-space
  exhaustion, move in value and return key.
- `get`/`contains`/`update`: reject out-of-range, wrong generation or nonoccupied
  before taking a view or mutating. `update` lends only the entry for the call;
  a missing key is distinct from a failed callback.
- `remove`: validate, move out value once, bump generation and push index onto
  free list; at maximum generation retire instead of wrapping. Missing remove
  makes no changes. Clear via removal, not by resetting generation history.
- Iterate live keys in slot order only for maintenance; tree, focus, output,
  command match and IPC order are separate explicit orderings. No slot reuse
  while a transaction retains a tombstone. Track live length independently of
  capacity. Use the flat vector rather than adding a second ordinal index: the
  verified `std.arena.Arena<Id,T>` is dense typed-ordinal storage, not a slot map.

Separately allocate monotonically increasing `u64` IPC node IDs (never reuse
within the session; checked increment). Hold a reverse ID → typed node map for
criteria; remove on logical deletion, even if rendering pins the tombstone.
IDs survive attach, detach, reparent and swap. Assign stable synthetic IDs to
scratch output and workspace; do not permit these as ordinary move destinations.

### Tree rules and mutation order

- Root owns ordered enabled outputs, a separate all-output registry, scratchpad
  queue and optional global fullscreen owner. Enabled output owns ordered
  workspaces and one active workspace. Workspace owns two lists: tiling children
  and stacking-ordered floating roots. Container is either a view leaf or a
  group with ordered children and a layout (`splith`, `splitv`, `tabbed`,
  `stacked`; the command `layout stacking` selects `stacked` on the wire).
  Each live group has exactly one owner edge; hidden scratch roots have no
  workspace edge. Parent and workspace links must agree in every descendant.
  Track valid detached/transient nodes only within a mutation, never across loop
  turns. No ancestor may become its own child.
- Implement detach, insert at index, replace in slot, workspace wrap, reap,
  raise floating and fullscreen-reparent once; all commands use those routines.
  Remember old placement, focus candidates and both workspaces before detaching;
  update backlinks and affected descendant workspace links; repair fullscreen
  owners and seat history, reap empty ancestors, arrange changed workspaces and
  capture events at the points the reference emits them. Preserve intentional
  singleton split wrappers; do not globally flatten one-child groups. A command
  reporting failure is not necessarily a no-op: wrapping a workspace before an
  unresolvable move can leave the wrapper. Guard cycles and impossible moves
  before edits unless the reference orders an observable edit first.
  (`// ref: sway/tree/container.c:container_detach`, `// ref: sway/tree/container.c:container_reap_empty`,
  `// ref: oracle/sway-ipc/scenarios.toml:workspace_move_to_missing_mark_wraps_children`)
- Store requested layout and previous split axis separately; split of a selected
  leaf can introduce an explicit wrapper. Allocate according to Sway's normalized
  child fractions (separate width/height; establish new child's default fraction,
  then normalize siblings). Subtract the capped gap budget, round each share
  as Sway does, and give the final child the residual. Suppress split gaps
  below tab/stack ancestors; otherwise floor the per-gap share. Do not round
  logical floating coordinates before the reference's integer boundaries. For tab/stack all children
  share the same usable region; leaf rect includes the title strip origin whereas
  a non-leaf child starts below it. Only the active branch is rendered. Apply
  outer and inner gaps, smart gaps and border edge policy before configuring
  client content. Use logical output coordinates, accounting for position,
  transform, scale and usable area; fullscreen uses the full output or root
  union, not the usable area. Do not arrange obscured siblings as a side effect of
  arranging the fullscreen subtree. (`// ref: sway/tree/arrange.c:apply_horiz_layout`,
  `// ref: sway/tree/arrange.c:apply_vert_layout`, `// ref: sway/tree/arrange.c:apply_tabbed_layout`,
  `// ref: sway/tree/arrange.c:apply_stacked_layout`, `// ref: sway/tree/arrange.c:arrange_workspace`)
- Each seat keeps most-recent-first node history; record ancestors on focus,
  including inactive workspaces; `focus parent` can select a group or workspace
  without changing the inactive view underneath. Derive direct-child `focus`
  arrays by filtering that history (not by visual stacking or current selection
  alone). On detach resolve fallback using old parent/workspace and surviving
  history before switching output; float raises alter only floating order.
  Keep previous workspace *name* for back-and-forth (may need recreation).
  Remove empty inactive workspaces when unused; preserve visible empty ones.
  Order numbered workspaces numerically, then named ones per Sway traversal.
  (`// ref: sway/input/seat.c:seat_get_focus_inactive`,
  `// ref: sway/tree/workspace.c:workspace_consider_destroy`,
  `// ref: sway/tree/workspace.c:workspace_switch`,
  `// ref: swayward/src/ipc/tree/workspaces.rs:order_focus`)
- Float roots preserve logical geometry and descendant layout. Clamp natural
  sizing against hints and configured limits; center initial floats and translate
  their center proportionally when output rectangles change. Restore tiling
  beside inactive tiling focus, not simply at the end. Moving to scratchpad first
  makes a floating root (which may be an entire group), saves its geometry and
  detaches it. Showing attaches on the destination workspace and focuses the
  inactive descendant; toggle/hide restores previous workspace focus and rotates
  scratchpad order. Keep shown entries in the queue but never serialize them
  twice. Tiling a scratch entry removes queue membership. Marks are ordered per
  container and globally unique, including on groups and hidden scratch children;
  moving a mark removes the old owner's mark and emits the appropriate changes.
  (`// ref: sway/tree/container.c:container_set_floating`,
  `// ref: sway/tree/container.c:floating_fix_coordinates`,
  `// ref: sway/tree/root.c:root_scratchpad_show`, `// ref: sway/tree/root.c:root_scratchpad_hide`,
  `// ref: swayward/src/command/targeted.rs:mark_target`,
  `// ref: swayward/src/ipc/tree/tests.rs:floating_group_keeps_its_children_and_place_in_scratchpad_order`)
- Fullscreen mode is 0/1/2 (none/workspace/global). Keep old geometry and unique
  owner backlink per scope; enable replaces conflicting owners and restores focus
  within the new subtree, disable restores floating geometry and normal layout.
  Reparent and swap repair both ownership and inactive focus, including moving
  the fullscreen placement to the new holder. Sticky floating roots follow the
  active workspace on their output, not the globally focused output. Exercise
  sticky+fullscreen and hidden scratchpad independently: neither is a synonym
  for an ordinary detached view. (`// ref: sway/tree/container.c:container_set_fullscreen`,
  `// ref: sway/tree/container.c:container_handle_fullscreen_reparent`,
  `// ref: oracle/sway-ipc/scenarios.toml:swap_fullscreen_focuses_new_holder`,
  `// ref: oracle/sway-ipc/scenarios.toml:sticky_fullscreen_floating_switch_keeps_source_unarranged`)

### Transactions and Wayland boundary

Maintain per-node mutable pending and published current state. At the end of
an IPC command batch or drained Wayland mutation, copy dirty node states to a
coalescing pending instruction set, keyed by generation-bearing IDs. Force
pending output modesets before the IPC reply. Keep at most one immutable
in-flight transaction; mutating while it waits changes only the next set.
Pin any tombstones and saved buffers until apply/release, including when a view
unmaps while waiting. Pending hierarchy/geometry are deliberately available to
IPC before apply; use current border and committed titlebar/visibility facts
where Sway does, not an all-current or all-pending clone. A container's links
(workspace, parent, children) are published even while a fullscreen window keeps
the layout away from it; its box and border then wait for the layout, as in Sway.

On promotion compare current and instruction content dimensions; configure
server-requested changed live views (not merely position-changed xdg views);
track only visible configured views as waiters. Keep old rendered buffers
while waiting, send frame-done to permit progress. Count an xdg waiter ready on
the surface **commit consuming the matching configure serial**, not on the
ack request alone. Ignore stale/duplicate notifications and release a waiter
whose surface is destroyed; commit initial map through the xdg lifecycle, not
at bare toplevel creation. At zero waiters or after 200 ms monotonic deadline,
apply all snapshots atomically, rebuild visibility/scene and release pins, then
promote the next batch. No waits in the command/socket handler. Client-originated
geometry updates don't themselves send another server resize. Phase 1 needs
real xkbcommon keymap memfd delivery, real configure/ack/commit for both `foot`
and the fixture, last-first `HEADLESS-N…1` enumeration, and startup output
focus/assignment. Phase 2 needs foreign-toplevel fixture requests routed through
the same tree mutations. (`// ref: sway/desktop/transaction.c:transaction_commit`,
`// ref: sway/desktop/transaction.c:transaction_progress`,
`// ref: sway/desktop/transaction.c:transaction_notify_view_ready_by_serial`,
`// ref: sway/desktop/xdg_shell.c:handle_commit`, `// ref: oracle/contrib/sway-ipc-run:SwayAdapter`)

## Pango and IPC geometry

`src/ffi/pango.blood` links `pangocairo-1.0`, `pango-1.0`, `gobject-2.0`.
Bind only these C calls for Phase 1–2; opaque pointer types, `gint`/`gboolean`
are C `int`, NULL language argument, no Cairo surface and no C WM logic:

| Function | Contract |
|---|---|
| `pango_font_description_from_string(const char *)` | Owned description; strip optional `pango:` before passing validated NUL-terminated font text. |
| `pango_font_description_get_family`, `pango_font_description_get_size` | Borrowed `const char *` and `gint` respectively; reject missing family or nonpositive size per `font`. |
| `pango_cairo_font_map_get_default(void)` | Borrowed `PangoFontMap *`, never unref it. |
| `pango_font_map_create_context(PangoFontMap *)`, `pango_context_set_round_glyph_positions(PangoContext *, gboolean)` | Owned context; set rounding to 0. |
| `pango_context_get_metrics(PangoContext *, const PangoFontDescription *, PangoLanguage *)` | Owned metrics, language NULL. |
| `pango_font_metrics_get_ascent`, `pango_font_metrics_get_descent` | `gint` from `PangoFontMetrics *`; baseline = ascent / 1024; height = baseline + descent / 1024 (truncate separately). |
| `pango_font_metrics_unref`, `g_object_unref`, `pango_font_description_free` | Release metrics, context and description respectively on each path. |

Keep numeric `font_height`, baseline and titlebar config; recompute on startup,
font changes and reload, invalidate layout on changed height or padding. Use
`h = font_height + 2 * titlebar_v_padding` (default 4; do not add titlebar
border thickness again). In parity runs use the oracle's `FONTCONFIG_FILE`
which selects Noto Sans Mono. A native Pango probe in the Blood dev shell
measured baseline 15, font height 19, titlebar 27 with that config, versus
13/17/25 with host DejaVu Sans Mono. Do not hard-code 27. The checked-in
`one_window` fixture has `h=27` with a `1270×1408` workspace: leaf `rect=(0,27,1270,1381)`,
`deco_rect=(0,0,1270,27)`, `window_rect=(2,0,1266,1379)`; use as a projection test.
(`// ref: common/pango.c:get_text_metrics`, `// ref: sway/commands/font.c:cmd_font`,
`// ref: sway/config.c:config_update_font_height`, `// ref: sway/tree/container.c:container_titlebar_height`,
`// ref: oracle/flake.nix:fontsConf`, `// ref: oracle/sway-ipc/fixtures/one_window.tree.json`)

For tree projection start `deco_rect` at pending outer rect minus pending parent
or workspace origin, width outer width, height `h`. Zero it for a fullscreen
node, missing workspace, or non-normal current border unless an applicable
non-floating tab/stack title is present (respect hide-lone-tab). For a tiled tab,
width is parent/workspace width divided by sibling count and x advances by that
width times sibling index. For stacked children advance y by `h * index`,
subtract `h * count` first for groups. Content geometry is separate: normal
border insets left/right/bottom, adds a title offset (own title or tab/stack
strip, not both); pixel border insets active sides and adds only a tab/stack
strip; none/CSD adds only that strip. No border inset for fullscreen. Clamp
client dimensions to at least one. `window_rect` derives from pending content
relative to pending outer rect except y is zero when the committed titlebar is
enabled. The node's exported `rect` is the pending outer box with y advanced
and height reduced by `deco_rect.height` (times sibling count for a stacked
parent). Compute this separately; do not feed the exported box back into
layout, content geometry, or percent. Scene-mutating apply and JSON projection
share geometry inputs but not rectangle spaces.
(`// ref: sway/ipc-json.c:get_deco_rect`, `// ref: sway/ipc-json.c:ipc_json_describe_view`,
`// ref: sway/ipc-json.c:ipc_json_describe_node`,
`// ref: sway/tree/view.c:view_autoconfigure`, `// ref: sway/desktop/transaction.c:arrange_children`)

## One lexer and handler registry, two entry contexts

Lex byte spans over validated text, retaining original spelling for diagnostics,
criteria regex and shell tails, and a cooked word path for ordinary operands.
Track quotes (single/double), escape, criteria brackets and delimiter state;
whitespace splits only where permitted. Never parse by splitting on spaces.
For config, join Sway's continuation lines first, then ignore blank lines and
whole-line comments (do not treat `#000000` in `output * bg` as a comment).
Recognize unquoted terminal brace tokens and the standalone-next-line opening
brace form; match malformed brace handling against the reference. Blocks are
prefix context, not a shell: opening a block returns `CMD_BLOCK` and pushes the
prefix onto the block stack without instantiating a mode or bar record before
children run (`sway/commands.c:356-360`, `sway/config.c:834-840`; `mode` creates
the mode only on `argc > 1` in `sway/commands/mode.c:48`, and `bar` appends to
`config->bars` only when a child subcommand succeeds in `sway/commands/bar.c:55-120`);
`output SELECTOR`, `input SELECTOR` and
`seat SELECTOR` accumulate selector settings using the same subdispatch for
inline and blocked versions. Nested `bar colors` and other valid subblocks
inherit their prefix; close restores it. `mode` children store bindings in that
mode, not the global default. Preserve mode/ID insertion order and Sway bar
defaults. Store top-level raw config for `GET_CONFIG` independently from loaded
includes; reload constructs fresh config without re-running `run_deferred_commands`
(which runs only at initial boot in `sway/main.c:374`, never in
`sway/commands/reload.c:do_reload`: during reload `exec_always` runs inline,
`exec` skips, and `CMD_DEFER` commands are not drained), keeps live tree IDs,
and uses the pinned reference for error/reload semantics.
(`// ref: sway/config.c:getline_with_cont`, `// ref: sway/config.c:detect_brace`,
`// ref: sway/config.c:read_config`, `// ref: sway/config.c:run_deferred_commands`,
`// ref: sway/commands/reload.c:do_reload`)

`set` defines/replaces an ordered symbol; scan `$` left to right, longest
matching known prefix first, unknown names left intact; skip escaped dollar,
collapse `$$` once, never rescan substituted text within that pass. In config
allow variable in command position (expand/re-lex before lookup); expand joined
words then re-lex args, protecting `set`'s name. In runtime identify criteria and
delimiters first, then dispatch command name before expansion of operands; do not
re-split a runtime substituted operand. Apply Sway's per-handler quote policy:
preserve shell quotes for `exec`/`exec_always` (stripping outer quotes when
`argc == 1` per `sway/commands/exec_always.c:40-46`), and do not pre-strip the
grammar of `set`, `mode`, binding and `for_window` payloads in config
(`sway/commands.c:410-423`). Parse config includes
in-place, relative to the including file, expand tilde/environment/globs in
shell-word order, canonicalize and dedupe for each load (including the main
file), never change the compositor cwd. Missing matches are nonfatal. For this
subset reject shell command substitution in include paths rather than run it;
document that difference from unrestricted Sway `wordexp` and bound nesting and
aggregate input (32 files deep, 8 MiB per config load).
(`// ref: sway/config.c:do_var_replacement`, `// ref: sway/config.c:load_include_configs`,
`// ref: sway/commands.c:config_command`, `// ref: sway/commands/set.c:cmd_set`)

For `RUN_COMMAND`, translate newlines to command separators as in the IPC
entry point; comma shares one criteria selection, semicolon clears it. Parse
and execute incrementally so a later syntax error does not roll back earlier
commands. Each command yields one result (not per target); empty segments
produce none; `CMD_INVALID` stops the rest, a normal failure continues, and
a multi-target command reports last failure unless invalid aborts it. An empty
match yields `No matching node.`; distinguish unknown or invalid command with
`parse_error: true`, ordinary failure with `parse_error: false`, and a success
with only `success: true`. Without criteria re-resolve seat focus for each
command; with criteria snapshot traversal-ordered keys at the start of that
semicolon group and revalidate before each use. Use the same executor for key
bindings, rules and IPC, with context for config-read, deferred boot, live seat,
and explicit rule target. No arbitrary config block syntax in IPC.
(`// ref: sway/commands.c:execute_command`, `// ref: sway/commands.c:cmd_results_to_json`)

Criteria are a conjunction of ordered `name[=value]` predicates within `[]`.
Support quoted regex with protected quote escapes (leave regex backslashes
intact otherwise), numeric `con_id` checked as decimal IPC ID, valueless
`floating`/`tiling`, `all`, `app_id`, `title`, `workspace`, `con_mark`, `shell`,
`urgent`, and Sway's `__focused__` comparisons at match time. Reject empty,
unterminated, unknown, invalid or missing-value criteria before command
dispatch; X11-only predicates are recognized but do not match a Wayland-only
property. Use the pinned first-party `regex` package (`blood pkg add regex`),
`regex.Matcher.compile` with `regex.CompileOptions`, then `regex.is_match`
(search, not `Matcher.matches`, which tests the whole input). Compile once per group/rule and
map `Refused` to invalid criteria, never to “no matches.” This is not a promise
of PCRE2 equivalence: log unsupported patterns as a documented compatibility
limit, never silently reinterpret them. Property predicates require a view
unless Sway admits container-level criteria; match groups by `con_id`/marks,
classify `[floating]`/`[tiling]` by direct `container_is_floating` (not
ancestry, matching pinned Sway `88869399` `sway/criteria.c:422-431` and oracle
scenario `floating_criteria_split_view_is_tiling` in `oracle/sway-ipc/scenarios.toml:644-647`),
and search hidden scratchpad subtrees as well as attached nodes. Match `for_window` once per rule/view when
its properties become eligible (including late changes), with stable rule IDs
for that config lifetime; apply `assign` at placement and `no_focus` at map.
(`// ref: sway/criteria.c:criteria_parse`, `// ref: sway/criteria.c:criteria_matches_container`,
`// ref: sway/criteria.c:criteria_matches_view`, `// ref: swayward/src/command/targeted.rs:matching_targets`,
`// ref: swayward/src/command/targeted.rs:run_for_window`)

### Dispatch coverage contract

Use registry key `(table, name)` and explicit config/runtime availability,
argument schema, handler, and capability result. Generate a registry acceptance
check against **all 90 rows** of `command-coverage.toml` (including duplicate
`fullscreen` across tables); every row either has implementation evidence or
an explicit named capability deviation. Oracle `reason` means unmeasured, not
permission to silently accept. The catalogue, linked scenarios and generators
are the exact subcommand acceptance workload, and Sway command sources settle
other branches/error strings. Break down as follows:

- Tree: `focus`, `workspace`, `rename`, `split`, `splith`, `splitv`, `splitt`,
  `layout`, `move`, `resize`, `floating`, `fullscreen`, `swap`, `sticky`,
  `scratchpad`, `kill`, `mark`, `unmark`, `urgent`. Implement the full fixture
  vocabulary including directional, output/workspace/mark/position targets,
  focus history, resize units and toggle cycles, not just top-level names.
- Node/options: `border`, `default_border`, `default_floating_border`,
  `new_window`, `new_float`, `gaps`, `smart_gaps`, `smart_borders`,
  `hide_edge_borders`, `title_format`, `title_align`, `show_marks`,
  `titlebar_border_thickness`, `titlebar_padding`, `font`, `opacity`,
  `inhibit_idle`, `allow_tearing`, `max_render_time`, `shortcuts_inhibitor`,
  `floating_minimum_size`, `floating_maximum_size`, `floating_modifier`,
  `default_orientation`, `workspace_layout`, `workspace_auto_back_and_forth`,
  `focus_wrapping`, `force_focus_wrapping`, `focus_follows_mouse`,
  `focus_on_window_activation`, `force_display_urgency_hint`, `mouse_warping`,
  `popup_during_fullscreen`, `tiling_drag`, `tiling_drag_threshold`. Store and
  apply observable tree/IPC fields in headless; attach physical/render effects
  to their owning backend/protocol, not an IPC fake.
- Config/session: `set`, `include`, `assign`, `for_window`, `no_focus`, `exec`,
  `exec_always`, `reload`, `exit`, `nop`, `mode`, `bar`, `output`, `input`,
  `seat`, `create_output`, `bindsym`, `bindcode`, `unbindsym`, `unbindcode`,
  `bindswitch`, `unbindswitch`, `bindgesture`, `unbindgesture`, `client.background`, `client.focused`, `client.focused_inactive`,
  `client.focused_tab_title`, `client.placeholder`, `client.unfocused`,
  `client.urgent`, `primary_selection`, `swaybg_command`,
  `swaynag_command`, `xwayland`. Parse/retain colors and background (solid
  color headless requires no process), output mode/position/scale/transform and
  enable/disable/power affect shared output state, binding data feeds mode and
  binding events. Recognize backend-dependent switches/gestures and Xwayland
  settings without pretending unavailable devices/features work (`xwayland
  disable` is valid); report unsupported active requests explicitly. Compare
  bar defaults and errors both with and without bars, and preserve separate
  input/seat selectors and defaults. `exec` defers until environment is ready;
  `exec_always` also runs on successful reload. `exit` emits shutdown and drains
  a bounded final flush. (`// ref: oracle/sway-ipc/command-coverage.toml`,
  `// ref: sway/commands.c:find_core_handler`, `// ref: sway/commands/exec_always.c:cmd_exec_process`)

## IPC listener, framing, requests, and events

Bind the requested `SWAYSOCK` when unused; otherwise choose
`$XDG_RUNTIME_DIR/sway-ipc.<uid>.<pid>.sock`. Reject paths too long for Unix
socket ABI and don't unlink another session's pathname. Publish mode 0600,
close-on-exec, unlink only owned socket on exit. Set exported child
`SWAYSOCK`, `I3SOCK`, `WAYLAND_DISPLAY`, `XDG_RUNTIME_DIR` before startup actions
and runtime exec; handle `DISPLAY` only if owned by this session (absent in
headless Wayland tests). Spawn `/bin/sh -c` with the preserved shell tail,
not an argv reconstruction that loses quoting. Preserve inherited environment; export session keys in the parent before
launching (including for separate Wayland/UI helpers), allowing the command's
`env` to inherit. Keep POSIX environment updates in the FFI boundary (`setenv`
and `unsetenv`, do not mutate while other threads read). `std.sys.command` builds a command,
`std.sys.spawn_io` with inherited streams/no stdin pipe and detached session
launches without waiting, `std.sys.IoChild.detach` hands ownership back to OS;
on Linux register `SIGCHLD` via direct libc FFI (`signalfd` + `waitpid` with
`WNOHANG` or `sigaction(SIGCHLD, SIG_IGN)` as in `sway/main.c:160`, since
`std.sys.Signal` covers only `Int`/`Term`/`Hup`/`Quit`/`Usr1`/`Usr2`). Do not assume detach reaps; test
exec produces a file bearing the actual display/socket vars and the loop remains
responsive. (`// ref: sway/ipc-server.c:ipc_init`,
`// ref: sway/commands/exec_always.c:cmd_exec_process`)

Each client owns RX cursor/header+body and TX byte cursor, event bitset and
poll token distinct from fd (generation check after deregistration). The
14-byte header is ASCII `i3-ipc`, then unsigned 32-bit byte count, then unsigned
32-bit request/event type, in **native endian** as Sway `memcpy` does (little
endian on our Linux targets). No trailing NUL in framing. Accumulate partial
header/body, consume exactly one frame at a time including zero-byte payloads,
process pipelined frames in order, retry interrupted I/O, stop on would-block,
and enable writable interest only while queued bytes remain. Use level
triggering and budget per turn (e.g. 64 KiB or 32 complete frames/client),
reschedule user-space pending work without sleeping; no busy poll when idle.
Read EOF closes once complete accepted requests are handled and queued replies
have had a bounded flush; incomplete frames at EOF are discarded. Reject bad
magic by closing the client; never resync. Cap materialized RX body at 4 MiB;
for oversized lengths discard incrementally with a fixed-size buffer until EOF
or the declared body ends (never allocate declared size, no reply, disconnect
when drained); a still-open incomplete frame stays silent. Cap TX at 4 MB per
client, disconnect slow readers at overflow. Unsupported type (including an
event as request) consumes frame, no reply, leaves connection alive. Query
payloads generally ignored except named queries below. Encode invalid command
UTF-8 as a valid JSON parse-error reply without echoing invalid raw bytes; this
is an explicit difference from the oracle's captured invalid-UTF-8 Sway reply.
Never crash, wedge, or change tree state for framing errors. Use a living
control connection to verify isolation.
(`// ref: sway/ipc-server.c:ipc_client_handle_readable`, `// ref: sway/ipc-server.c:ipc_send_reply`,
`// ref: swayward/src/ipc/server/transport.rs:read_frame`, `// ref: oracle/sway-ipc/fuzz/wire-fuzz.json`)

Use `std.sys.Unix.listen_with_mode` and `accept`, `std.sys.Net.set_nonblocking`
on listener and accepted descriptors, `recv_upto` and `send_from` on the Unix
streams, and `std.sys.Poll` register/modify/deregister/wait; `send` is a
write-all API and not suitable. Acquire/close one owner per fd. Check
`WouldBlock` distinctly from EOF and other errors. Do not use `std.json.Framer`
for i3 framing. Request reply type echoes request except events (high bit set).

| Type | Projection / effect |
|---:|---|
| 0 `RUN_COMMAND` | Results array in command order, commit dirty/modeset before reply; empty input returns `[]`. |
| 1 `GET_WORKSPACES` | Output traversal order; name, num, output, rect, visible, focused, urgent and reference node fields; `visible` means active on its output, `focused` means the default seat's workspace. |
| 2 `SUBSCRIBE` | Decode names array in order. Non-array/invalid JSON → failure with connection kept; OR known bits as consumed (including before an unknown name); unknown/non-string → failure. Empty array succeeds, no reset. Successful request naming tick queues its initial tick immediately after acknowledgement. |
| 3 `GET_OUTPUTS` | Enabled ordered outputs, then disabled/non-desktop when present; mode, scale, transform, `current_workspace`, etc. `focused` means output of focused workspace, not exact node focus. |
| 4 `GET_TREE` | Recursive root, synthetic `__i3` / `__i3_scratch` before enabled outputs, then workspaces and containers. Preserve array order, `focus` histories, marks, leaf-only properties and null/omission conventions. `percent` from child area/parent area when parent dimensions are nonzero. Hidden scratch entries only in synthetic scratch workspace's `floating_nodes`; its `focus` contains all scratch queue IDs in reverse order, including shown entries. |
| 5 `GET_MARKS` | Flatten per-node marks in root traversal: enabled outputs, hidden scratch roots and descendants, then saved workspaces on the fallback output. |
| 6 `GET_BAR_CONFIG` | Empty payload → ordered ID array; ID → Sway bar config incl. colors and defaults; missing → `{ "success": false, "error": "No bar with that ID" }`. |
| 7 `GET_VERSION` | `major`, `minor`, `patch`, `human_readable`, `variant`, `loaded_config_file_name`; report actual bloodward version/build, not spoofed Sway provenance. |
| 8 `GET_BINDING_MODES` | Names in creation order with `default` first. |
| 9 `GET_CONFIG` | `{ "config": "…" }` from current main config text, not a generated representation. |
| 10 `SEND_TICK` | Broadcast `first:false` and payload before enqueuing success reply. |
| 11 `SYNC` | `{ "success": false }`; intentionally unimplemented by Sway. |
| 12 `GET_BINDING_STATE` | `{ "name": "…" }` active mode. |
| 100 `GET_INPUTS` | Array of live devices, identifiers, seat/input-derived fields per `ipc_json_describe_input`; no fictitious physical devices. |
| 101 `GET_SEATS` | Seats (normally `seat0`), devices, capabilities, exact focused node ID or zero. |

`@derive(std.Json)` for fixed DTOs (rect, version, simple replies, event
payloads); use `std.json.encode` and `std.json.decode` for these/arrays. Build
heterogeneous tree/seat/output nodes with `std.json.Writer` (shared base
fields plus explicit per-kind fields), not tagged Blood enums as wire shapes.
Distinguish null (`field_null`) from absent (skip emitting); `field_opt` is for
omission. Use the pinned schema and JSON fixtures field-by-field; compare both
raw output and normalized data (normalization is for unstable IDs/pids, not
geometry or ordering). Command success/failure objects may be distinct DTOs.
(`// ref: include/ipc.h`, `// ref: sway/ipc-server.c:ipc_client_handle_command`,
`// ref: sway/ipc-json.c:ipc_json_create_node`, `// ref: sway/ipc-json.c:ipc_json_describe_node_recursive`,
`// ref: sway/ipc-json.c:ipc_json_describe_bar_config`, `// ref: sway/tree/root.c:root_for_each_container`,
`// ref: oracle/sway-ipc/normalize.toml`)

All **nine oracle** event families plus Sway's additional bar-state extension
(type = `0x80000000 | number`):

| # | Name | Payload and emission boundary |
|---:|---|---|
| 0 | `workspace` | `change`, `old`, `current` (nullable tree snapshots); on init/empty/focus/move/rename/urgent/reload as applicable. Snapshot old before its removal. |
| 1 | `output` | `change:"unspecified"` after output config/topology change; no invented output payload. |
| 2 | `mode` | `change` mode name, `pango_markup` flag on switch. |
| 3 | `window` | `change`, `container`; new/close/focus/title/fullscreen_mode/move/floating/urgent/mark as triggered. Capture close with valid metadata; groups and leaves aren't interchangeable. |
| 4 | `barconfig_update` | Bar-config object after runtime config change, not wrapped in `change`. |
| 5 | `binding` | `change:"run"`, `binding` (command, input type, symbol, input code(s), modifiers); emit from actual binding execution. |
| 6 | `shutdown` | `change:"exit"` or `"restart"` as applicable, before socket teardown. |
| 7 | `tick` | `first:true,payload:""` to a successful subscribing client requesting tick; `first:false,payload` broadcast from type 10. |
| 21 | `input` | `change`, `input` device snapshot on add/remove and keymap/layout/libinput changes when present. |
| 20 | `bar_state_update` | Sway extension outside oracle's nine-family list: `id`, `visible_by_modifier`, on state change. |

Events are independent ordered frames, filtered per connection, and can precede
a command reply; do not push all events to next turn or coalesce same-family
changes. Tick marks a position in the subscriber stream, **not** an xdg
transaction fence. Verify event family, order, exact change strings and payload
shapes against the reference senders and oracle checkpoints. (`// ref: sway/ipc-server.c:ipc_event_workspace`,
`// ref: sway/ipc-server.c:ipc_event_binding`, `// ref: sway/ipc-server.c:ipc_event_bar_state_update`,
`// ref: oracle/contrib/sway-ipc-run:EVENTS`, `// ref: oracle/contrib/sway-ipc-run:EventSubscription`)

## Execution units and gates

Paths below are implementation destinations. Budget caps count handwritten
production code; tests and generated Wayland bindings tracked separately. Each
unit runs the common gate from repo root once the Blood package exists:

```sh
nix develop --command bash -ec 'blood check; blood test --engine native; blood lint'
mkdir -p build
nix develop --command blood build bloodward.main --release --opt 3 --lto thin -o build/bloodward
```

| Unit | Files / cap | Extra gate (inside `nix develop` unless noted) |
|---|---|---|
| 1A: SlotMap, initial output/workspace, map/unmap | `src/tree/slot_map.blood`, `src/tree/model.blood` (0.75k toward tree total) | `blood test --engine native -k slot_map --seeds 0:128`; `blood test --engine native -k tree_invariants`. |
| 1B: live listener and initial queries, exec | `src/ipc/frame.blood`, `src/ipc/server.blood`, `src/ipc/replies.blood`, `src/command/session.blood` (0.85k IPC + 0.25k command toward totals) | `blood test --engine native -k ipc_frame --seeds 0:128`; GET_VERSION smoke below. |
| 1C: shared lexer, adapter config, Pango, initial arrange/transactions | `src/command/lexer.blood`, `src/command/config.blood`, `src/ffi/pango.blood`, `src/tree/arrange.blood`, `src/tree/transaction.blood` (0.65k command + 0.15k FFI + 0.8k tree toward totals) | `blood test --engine native -k title_geometry`; `blood test --engine native -k transaction`; adapter `empty` then `one_window`. Requires Phase 0 Wayland boundary plus Phase 1 shell/keyboard/output. |
| 2A: structural and layout parity | remaining `src/tree/{focus,workspace,container,floating,scratchpad}.blood`, extend arrange & transaction (**5.5k cumulative tree**) | `blood test --engine native -k tree_invariants --seeds 0:256`; split/tab/stack, moving, scratch and fullscreen smoke scenarios. |
| 2B: command registry and execution | `src/command/{dispatch,criteria,tree_ops,settings,bindings}.blood`, extend config/session (**4.5k cumulative command**) | `blood test --engine native -k command --seeds 0:128`; census check and baseline command/state replay. |
| 2C: schema/events, full suite | `src/ipc/{schema,events}.blood`, extend replies/server (**2.7k cumulative IPC**) | `blood test --engine native -k ipc`; event and all corpus commands below. |

Core totals 12.85k incl. Pango; allow ~2.15k for headless boot/shim/shell and
protocol prerequisites through Phase 2 (~15k cumulative target; count actual
code before expanding scope). Charge future shared protocol, renderer and
hardware work against the remaining 20k maximum, including any prereq overrun;
no >35k plan justified by counting the same files twice. Pango is part of the
existing FFI allowance; C trampoline still ≤400 LOC.

Property tests in `*_tests.blood`, using builtin seeded test blocks and
`std.r#test` helpers, no new property-test dependency. Model SlotMap against a
simple live list, force retirement near max generation, independently track
old keys. After randomized attach/move/swap/hide/unmap check acyclicity,
reachability, owner backlinks, unique marks/IDs, live focus lists, scratch and
fullscreen consistency. Check layout bounds/rounding and snapshot immutability
across waiting/duplicate serial/timeout/close, with explicit simulated time.
Split a stream at every header/body boundary and randomized chunks, test write
cursor accounting and request/event order; lexer tests cover quotes, delimiters,
escaped dollars, color, include cycles, partial success and criteria no-match.
Use host-temp or MemFs only to test include resolution, not in pure kernels.
For each regression, observe red before implementation. Add public `bench_*`
functions taking `mut b: std.perf.Bencher` and returning `u64`, **no**
`needs`/`fails`/`requires`/type parameters. Feed fixture-shaped pure values to
layout, lexer, compiled criteria, framer and JSON encoding (consume outcome so
optimizer can't discard work). Run `nix develop --command blood bench`;
record baseline samples and check hot paths with allocation profiling, not wall
clock assertions in unit tests.

### Oracle progression

1. Raw smoke (run inside the dev shell from repo root; run as a normal user):

   ```sh
   d=$(mktemp -d)
   trap 'if [ -n "${pid:-}" ]; then kill "$pid" 2>/dev/null || :; wait "$pid" 2>/dev/null || :; fi; rm -rf "$d"' EXIT
   printf '%s\n' 'font monospace 10' 'default_border normal 2' \
     'output * mode 1270x1408' 'output * bg #000000 solid_color' > "$d/config"
   XDG_RUNTIME_DIR="$d" WLR_BACKENDS=headless WLR_HEADLESS_OUTPUTS=1 SWAYSOCK="$d/ipc" \
     build/bloodward -c "$d/config" &
   pid=$!
   python3 - "$d/ipc" <<'PY'
   import json, socket, struct, sys, time
   with socket.socket(socket.AF_UNIX) as s:
       s.settimeout(2)
       for _ in range(100):
           try:
               s.connect(sys.argv[1]); break
           except (FileNotFoundError, ConnectionRefusedError):
               time.sleep(.02)
       else:
           raise SystemExit('IPC did not start')
       with s.makefile('rb') as f:
           s.sendall(struct.pack('=6sII', b'i3-ipc', 0, 7))
           magic, length, kind = struct.unpack('=6sII', f.read(14))
           assert magic == b'i3-ipc' and kind == 7 and length < 65536
           data = json.loads(f.read(length))
           assert {'major', 'minor', 'patch', 'human_readable', 'variant', 'loaded_config_file_name'} <= data.keys()
           print(data)
   PY
   ```

2. **Harness prerequisite (separate oracle change, not this spec's worktree):**
   this oracle revision does not register `bloodward`. Locally add an adapter
   inheriting `SwayAdapter`, with unchanged config, invocation, capabilities,
   synthetic output-name mapping and fixture clients. Register the candidate
   and its own build commit/snapshot label, parse its own `GET_VERSION` build
   metadata; preserve clean pin verification for Sway and candidate rather
   than masquerading as `--compositor sway`. Review applicability/normalization
   under the candidate name: use Sway's comparison rules, not swayward's
   deviations. Build both clean pinned binaries with ignored build dirs (or
   runner provenance rejects them). Validate harness `--help` and
   `fuzz-self-test --binary "$SWAY"`; the commands below are executable once
   the candidate registration and implementation exist. Absolute `SWAY` is the
   pinned binary, `BW` the candidate and `OUT` a temp directory. Run with foot,
   Wayland scanner, C compiler, pkg-config and a working user systemd scope
   available (the pinned runner uses it).

   ```sh
   export BW="$PWD/build/bloodward"
   export SWAY="$HOME/hacking/sway/build/sway/sway"  # actual clean pinned build path
   export OUT=$(mktemp -d)
   cd "$HOME/hacking/swayward-wm/oracle"
   FONTCONFIG_FILE=$(nix develop --command printenv FONTCONFIG_FILE) || exit 1
   export FONTCONFIG_FILE
   fc-match monospace  # must resolve to Noto Sans Mono
   ./contrib/sway-ipc-run fuzz-self-test --binary "$SWAY"
   ./contrib/sway-ipc-run scenarios --compositor bloodward --binary "$BW" --scenario empty --out "$OUT/empty.toml"
   ./contrib/sway-ipc-run scenarios --compositor bloodward --binary "$BW" --scenario one_window --out "$OUT/one.toml"
   ./contrib/sway-ipc-run scenarios --compositor bloodward --binary "$BW" --scenario two_split_h --scenario two_split_v --scenario tabbed --scenario stacked --scenario two_outputs --out "$OUT/layout.toml"
   ./contrib/sway-ipc-run scenarios --compositor bloodward --binary "$BW" --corpus state --out "$OUT/state.toml"
   ./contrib/sway-ipc-run scenarios --compositor bloodward --binary "$BW" --corpus events --out "$OUT/events.toml"
   ./contrib/sway-ipc-run i3-derived --compositor bloodward --binary "$BW" --out "$OUT/i3-derived.toml"
   ./contrib/sway-ipc-run random --compositor bloodward --binary "$BW" --generator v1 --out "$OUT/random-v1.toml"
   ./contrib/sway-ipc-run random --compositor bloodward --binary "$BW" --generator v2 --out "$OUT/random-v2.toml"
   ./contrib/sway-ipc-run differential --a sway --a-binary "$SWAY" --b bloodward --b-binary "$BW" --generator v3 --seed 0 --seeds 32 --steps 40 --out "$OUT/random-v3.toml"
   ./contrib/sway-ipc-run command-fuzz --compositor bloodward --binary "$BW" --budget local --out "$OUT/command-fuzz.toml"
   ./contrib/sway-ipc-run wire-fuzz --compositor bloodward --binary "$BW" --budget local --out "$OUT/wire-fuzz.toml"
   ```

3. Inspect result counts (nonzero exercised rows per corpus, zero crashes and
   harness errors, zero **unexplained** mismatches; an exit code alone is not
   evidence). Keep identical expected baseline, preserve minimized reproducer
   and raw vs normalized request/response for every divergence. Specifically
   account for the invalid-UTF-8 reply difference without hiding other framing
   mismatches; require the compositor to stay healthy on all malformed input.
   Only approved documented deviations may remain at the Phase 2 gate, and
   report those separately from exact parity. Distinguish Wayland i3-derived
   replay from the later real i3/X11 suite. The v3 generator is online at this
   revision; use differential rather than nonexistent committed v3 fixtures.
   (`// ref: oracle/contrib/sway-ipc-run:require_clean_binary`,
   `// ref: oracle/contrib/sway-ipc-run:random_main`,
   `// ref: oracle/contrib/sway-ipc-run:differential_main`,
   `// ref: oracle/sway-ipc/scenarios.toml`)

### Toolchain verification for implementers

The spec uses API names/contracts rather than uncompiled Blood implementation
snippets. In the 0.0.30 dev shell, `blood guide std`, `blood guide ffi`,
`blood guide testing`, `blood guide perf` and `blood guide packages` describe
syntax and execution. In a scratch package run `blood check` first (the map is
empty in the current manifest-less design checkout), then:

```sh
blood map --sig 'std.json.*'
blood map --sig 'std.sys.Unix.*'
blood map --sig 'std.sys.Process.*'
blood map --sig 'std.arena.*'
blood show --docs std.sys.Unix std.sys.Net std.sys.Process std.sys.Command std.sys.SpawnOptions std.sys.IoChild.detach std.sys.Poll std.mem.Arena
blood pkg add regex
blood map --sig 'regex.Matcher.compile' 'regex.is_match'
```

`std.sys.Unix` and `std.sys.Process` service members require `blood show`, not
just wildcard map results. Keep `std.mem.Arena` service at temporary FFI/string
boundaries (`std.ffi.CStr` conversion), not in persistent storage or pure bench
entry points. Use reusable caller-owned scratch vectors for the pure passes;
no assumed `std.slot_map`, process-spawn method on `Unix`, or fictitious JSON
socket framer. Actual live gate results require the future compositor binary;
source and compiler inspection is not corpus conformance.
