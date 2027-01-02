# Specification 03: Bare-Metal Hardware Backend, Sway 1.12 Protocols, Phase 4 Native Xwayland & Verification Gates

**Scope:** Phases 3–4 of `bloodward` — bare-metal KMS/DRM/GLES2/libinput backend, Cairo/Pango titlebars, the 23 in-scope Sway 1.12 Wayland protocol modules (26 XMLs), committed Phase 4 native `Xwayland` (`libxcb`), hard LOC/binary/RSS/CPU/profiling gates, and implementation `mu3` coding units.

**Toolchain baseline:** `blood 0.0.30` (`clang` + `ld.lld`, `flake.nix` devShell). All CLI flags below are verified against `blood 0.0.30`.

**Callback invariant (from `docs/DESIGN.md` §3):** Because Blood `0.0.30` `@c_fn` exports may only declare `extern service` needs (no Blood `Backend`/`Clock`/`std.mem.Arena` effects), every C callback from `libseat`, `libdrm` page-flip, and `libwayland-server` routes through `src/ffi/shim.c` (hard cap `<= 400 LOC`) into a fixed-capacity lock-free/single-thread ring buffer drained by the outer pure-Blood `std.sys.Poll` event loop (`libxcb` is not callback-driven; its fd is polled directly via `xcb_poll_for_event`). **Synchronous `new_id` rule:** For Wayland requests carrying a `new_id` argument, `wl_resource_create` (and `wl_resource_set_implementation`) MUST execute synchronously inside the C shim/callback before enqueuing the event into the ring buffer, so pipelined Wayland requests targeting that object ID in the same wire buffer never fail with "invalid object".

---

## 1. Phase 3 Bare-Metal Hardware Stack (`src/backend/`, `src/render/`)

Target LOC budget for Phase 3 hardware + rendering: **~4.5–6.0k LOC** (`src/backend/drm.blood` + submodules `<= 4,000 LOC`, `src/render/` `<= 2,000 LOC`).
Minimalism benchmark: `oxwc/lib/owl` implements `libseat` + DRM/GBM + EGL/GLES2 + `libinput` + Xwayland + 21 protocols in **13,046 LOC** total (`session.c`: 180, `render.c`: 1,258, `input.c`: 1,364, `xwayland.c`: 1,269).

### 1.1 Session & VT Switching (`libseat`)

- **Library:** `libseat` (`seatd` / `logind` / `builtin` transparently).
- **Initialization:**
  - `libseat_open_seat(&seat_listener, userdata)` via `src/ffi/shim.c` trampoline; register `libseat_get_fd(seat)` in `std.sys.Poll` (`POLLIN`).
  - Pump `libseat_dispatch(seat, 0)` until initial `enable_seat` arrives (or fail fast if no seat).
  - All privileged device opens (`/dev/dri/card*`, `/dev/input/event*`) MUST go through `libseat_open_device(seat, path, &fd)` and track `(device_id, fd)` so `libseat_close_device(seat, device_id)` releases them cleanly.
  // ref: owl/src/session.c:owl_session_init
  // ref: owl/src/session.c:owl_session_open_device
- **VT switching (`Ctrl+Alt+F1..F12`):**
  - Intercepted in keyboard handler before client forwarding; invokes `libseat_switch_session(seat, vt)`.
  // ref: owl/src/session.c:owl_vt_switch
  // ref: owl/src/input.c:handle_keyboard_key
- **Suspend/resume lifecycle:**
  - On `disable_seat`: mark `session_active = false`, suspend `libinput` (`libinput_suspend`), stop scheduling DRM commits/page-flips, and immediately acknowledge via `libseat_disable_seat(seat)` (never block `disable_seat`).
  - On `enable_seat`: mark `session_active = true`, resume `libinput` (`libinput_resume`), re-scan DRM connectors (outputs may have changed while inactive), force modeset on all enabled outputs, mark full-output damage, and schedule repaint.
  // ref: owl/src/session.c:on_disable_seat
  // ref: owl/src/session.c:on_enable_seat

### 1.2 Display Modesetting, Hotplug & EDID (`libdrm` + `libudev` + `libdisplay-info`)

- **Primary GPU discovery:**
  - Enumerate `drm` subsystem via `libudev` (`card[0-9]*` with `ID_SEAT` matching `libseat_seat_name`, preferring `boot_vga == 1`), open via `libseat_open_device`.
  - Query `DRM_CAP_DUMB_BUFFER`, `DRM_CAP_TIMESTAMP_MONOTONIC`, and `DRM_CAP_ADDFB2_MODIFIERS`.
  - Attempt `drmSetClientCap(fd, DRM_CLIENT_CAP_UNIVERSAL_PLANES, 1)` and `drmSetClientCap(fd, DRM_CLIENT_CAP_ATOMIC, 1)`. Record `use_atomic: bool`.
  // ref: wlroots/backend/drm/drm.c:check_drm_features
  // ref: wlroots/backend/drm/drm.c:init_drm_resources
- **Connector & CRTC allocation:**
  - On startup and every `libudev` DRM `change` uevent (monitor fd registered in `std.sys.Poll`), call `drmModeGetResources` and diff connected connectors against active `Output` entries.
  - Connector name follows DRM/Sway convention (`eDP-1`, `DP-1`, `HDMI-A-1`, etc.) using `drmModeGetConnectorTypeName` + `connector_type_id`.
  - Allocate a free CRTC compatible with `encoder->possible_crtcs` (bipartite match if multiple outputs change simultaneously).
  - Select preferred mode (`DRM_MODE_TYPE_PREFERRED`) or highest-resolution/highest-refresh fallback; compute exact refresh rate in mHz from pixel clock (`calculate_refresh_rate`).
  // ref: owl/src/owl.c:scan_connectors
  // ref: owl/src/owl.c:handle_drm_hotplug
  // ref: wlroots/backend/drm/util.c:match_connectors_with_crtcs
  // ref: wlroots/backend/drm/util.c:calculate_refresh_rate
- **EDID parsing (`libdisplay-info`):**
  - Read the connector's `EDID` DRM property blob (`drmModeGetPropertyBlob`), parse via `di_info_parse_edid(data, len)`, extract `make` via `di_info_get_make` (mapping the PNP ID to a vendor name, falling back to the raw PNP ID only when unknown), `model` (`di_info_get_model`), `serial` (`di_info_get_serial`), and physical dimensions (`mmWidth`/`mmHeight`) for `wl_output.geometry`, `GET_OUTPUTS`, and Sway `output "Make Model Serial"` matching. Free with `di_info_destroy`.
  // ref: wlroots/backend/drm/util.c:parse_edid
- **Atomic vs. Legacy commit path:**
  - **Atomic path (`use_atomic == true`):**
    - Cache connector (`CRTC_ID`, `DPMS`), CRTC (`ACTIVE`, `MODE_ID`, `GAMMA_LUT`, `GAMMA_LUT_SIZE`), and primary plane (`FB_ID`, `CRTC_ID`, `SRC_X/Y/W/H`, `CRTC_X/Y/W/H`, `IN_FENCE_FD`, `FB_DAMAGE_CLIPS`) property IDs once at init.
    - Modeset commits use `DRM_MODE_ATOMIC_ALLOW_MODESET` (synchronous or nonblock with `DRM_MODE_PAGE_FLIP_EVENT`); steady-state flips use `DRM_MODE_ATOMIC_NONBLOCK | DRM_MODE_PAGE_FLIP_EVENT`.
    - Test-only validation (`wlr-output-management` `.test` request) uses `DRM_MODE_ATOMIC_TEST_ONLY | DRM_MODE_ATOMIC_ALLOW_MODESET`.
    // ref: wlroots/backend/drm/atomic.c:atomic_commit
    // ref: wlroots/backend/drm/atomic.c:create_mode_blob
    // ref: wlroots/backend/drm/atomic.c:create_gamma_lut_blob
    // ref: wlroots/backend/drm/atomic.c:create_fb_damage_clips_blob
  - **Legacy fallback (`use_atomic == false`):**
    - Modeset via `drmModeSetCrtc`, DPMS via `drmModeConnectorSetProperty` (`DPMS`), gamma via `drmModeCrtcSetGamma`, steady-state flip via `drmModePageFlip(..., DRM_MODE_PAGE_FLIP_EVENT, output_id)`.
    // ref: wlroots/backend/drm/legacy.c:legacy_crtc_commit
    // ref: wlroots/backend/drm/legacy.c:drm_legacy_crtc_set_gamma
- **Page-flip pacing:**
  - Register `drm_fd` in `std.sys.Poll`. On `POLLIN`, call `drmHandleEvent` (shim dispatches `page_flip_handler2` into the event ring buffer with `(crtc_id, tv_sec, tv_usec, sequence)`).
  - Never queue a second flip on an output while `page_flip_pending == true`; coalesce damage until the flip completes, then release the previous front `gbm_bo` (`gbm_surface_release_buffer`), flush `wl_surface.frame` callbacks, emit `wp_presentation_feedback.presented`, and render the next frame if dirty. If an output has pending `wl_surface.frame` callbacks but no damage (so no page flip is scheduled), arm a one-shot refresh-interval timer on `std.sys.TimerHeap` to flush those frame callbacks so clients committing `wl_surface.frame` without damage never stall forever.

### 1.3 GPU Rendering (`gbm` + `EGL` + `GLES2`)

- **Device & context setup:**
  - `gbm_create_device(drm_fd)` → `eglGetPlatformDisplay(EGL_PLATFORM_GBM_KHR, gbm_dev, null)` → `eglInitialize` → `eglBindAPI(EGL_OPENGL_ES_API)`.
  - Choose `EGLConfig` matching `DRM_FORMAT_XRGB8888` / `DRM_FORMAT_ARGB8888` (`EGL_NATIVE_VISUAL_ID`), create GLES 2.0 context (`EGL_CONTEXT_CLIENT_VERSION = 2`), prefer `EGL_KHR_no_config_context` + `EGL_KHR_surfaceless_context` when available.
  - Per-output swapchain: `gbm_surface_create_with_modifiers` (fallback `gbm_surface_create` with `GBM_BO_USE_SCANOUT | GBM_BO_USE_RENDERING`) + `eglCreatePlatformWindowSurface`. Cache DRM framebuffer ID (`drmModeAddFB2WithModifiers` / `drmModeAddFB2`) on `gbm_bo` user data with a destroy callback (`drmModeRmFB`).
  // ref: owl/src/render.c:owl_render_init
  // ref: owl/src/render.c:get_framebuffer_for_bo
  // ref: wlroots/render/gles2/renderer.c:gles2_buffer_get_or_create
- **Shaders (minimal 3-program set):**
  1. `quad_rgba`: solid colored rectangle (borders, titlebar background, output background, session-lock blanking).
  2. `tex_rgba` / `tex_rgbx`: standard `GL_TEXTURE_2D` sampling (SHM buffers, linear DMA-BUFs, Cairo titlebar textures, cursor).
  3. `tex_external`: `GL_TEXTURE_EXTERNAL_OES` (`#extension GL_OES_EGL_image_external : require`) for opaque/YUV/tiled DMA-BUFs imported via `EGLImage`.
  // ref: owl/src/render.c:init_shaders
  // ref: wlroots/render/gles2/pass.c:render_pass_add_texture
  // ref: wlroots/render/gles2/pass.c:render_pass_add_rect
- **DMA-BUF import (`linux-dmabuf-v1`):**
  - Query supported `(fourcc, modifier)` pairs at init via `eglQueryDmaBufFormatsEXT` and `eglQueryDmaBufModifiersEXT` (advertise via `zwp_linux_dmabuf_feedback_v1` feedback table + legacy `modifier` events).
  - On client buffer commit: `eglCreateImageKHR(EGL_LINUX_DMA_BUF_EXT, ...)` with plane fds, offsets, strides, and optional `DMA_BUF_PLANE*_MODIFIER_{LO,HI}_EXT`, then bind to texture via `glEGLImageTargetTexture2DOES` (`GL_TEXTURE_2D` for RGB/external-only=false, `GL_TEXTURE_EXTERNAL_OES` when `external_only == true`).
  - Destroy `EGLImageKHR` and release `wl_buffer.release` once GPU finishes or buffer is replaced.
  // ref: owl/src/render.c:init_dmabuf_formats
  // ref: owl/src/render.c:owl_dmabuf_import
  // ref: wlroots/render/gles2/texture.c:gles2_texture_create
- **`wl_shm` upload:**
  - Read `wl_shm_buffer_begin_access` / `get_data` / `get_stride` / `get_format` (`WL_SHM_FORMAT_ARGB8888`, `WL_SHM_FORMAT_XRGB8888`).
  - Full upload on first attach or size change (`glTexImage2D` with `GL_BGRA_EXT`); partial damage upload using `GL_EXT_unpack_subimage` (`GL_UNPACK_ROW_LENGTH_EXT`, `GL_UNPACK_SKIP_PIXELS_EXT`, `GL_UNPACK_SKIP_ROWS_EXT`, `glTexSubImage2D`) so incremental terminal/editor repaints avoid full-surface copies.
  - Send `wl_buffer.release` immediately after `glTexSubImage2D` returns (CPU pixels are copied into GL driver memory).
  // ref: owl/src/render.c:owl_render_upload_texture
  // ref: wlroots/render/gles2/texture.c:gles2_texture_update_from_buffer
- **Damage-tracked painter's pass:**
  - Per-output `DamageRing` (up to 16 disjoint `Rect`s; coalesce to bounding box if overflow) tracking the last **3 frames'** damage (triple-buffer safe via `EGL_EXT_buffer_age`, falling back to full-output damage only if `buffer_age == 0 || buffer_age > 3` so `buffer_age == 3` retains damage tracking).
  - If `output.damage.is_empty()` and no pending screencopy/modeset, **skip rendering completely** (zero GPU work, zero DRM commits); if any surface on that output still has pending `wl_surface.frame` callbacks, schedule a one-shot refresh-interval timer via `std.sys.TimerHeap` to flush them (arming no timer when none are pending, preserving 0 idle wakeups).
  - Render order per output (strict Sway 1.12 Z-order, `sway/tree/root.c:47-53`):
    1. If session locked (`ext-session-lock-v1`): render only the output's lock surface over black, or solid `#990000` if the lock was abandoned. Never draw the normal scene or its cursor. Submit the lock generation with the flip; count it as presented only on that flip's DRM completion.
    2. Otherwise: output wallpaper/solid color → `shell_background` → `shell_bottom` → `tiling` (tiled workspace containers: borders + titlebars + client surface trees) → `floating` → `shell_top` → `fullscreen` → `fullscreen_global` → `unmanaged` (Xwayland override-redirect) → `shell_overlay` → popups (with their parent layer) → software cursor. (Note: `fullscreen` and `fullscreen_global` render *above* `shell_top` so bars do not cover fullscreen windows.)
  - Clip GL draws with `glScissor` per damage rect; pass damage rects to `FB_DAMAGE_CLIPS` on atomic DRM when supported.
  // ref: owl/src/render.c:owl_render_frame
  // ref: sway/sway/desktop/output.c:output_configure_scene

`p3-render` provides the physical-output painter and EGL dma-buf import API.
The shell/buffer unit still owns dma-buf negotiation and the layer-shell globals;
Xwayland layers arrive with Xwayland. The current primary-plane swapchain
tries linear explicitly, then the driver's default layout. Color repair uses
EGL buffer age; KMS damage clips are not yet submitted.

### 1.4 Input Pipeline (`libinput` + `libxkbcommon` + `libXcursor`)

- **Device management:**
  - `libinput_udev_create_context(&interface, userdata, udev)` with `open_restricted`/`close_restricted` bridged to `libseat_open_device`/`libseat_close_device`, `libinput_udev_assign_seat(li, seat_name)`.
  - Register `libinput_get_fd(li)` in `std.sys.Poll`. On `POLLIN`, call `libinput_dispatch` and drain `libinput_get_event` in a loop.
  - Apply Sway `input <id|type:*>` config (tap-to-click, natural scroll, accel profile/speed, left-handed, middle emulation, click method, send_events) on `LIBINPUT_EVENT_DEVICE_ADDED` and live config reload.
  // ref: owl/src/input.c:owl_input_init
  // ref: owl/src/input.c:apply_device_config
  // ref: sway/sway/input/libinput.c:set_tap
- **Keyboard & XKB:**
  - Compile keymap via `xkb_keymap_new_from_names` from Sway `xkb_layout`/`xkb_variant`/`xkb_options`/`xkb_rules`/`xkb_model`. Serialize once into a sealed `memfd_create` (`MFD_CLOEXEC | MFD_ALLOW_SEALING`) and send on `wl_keyboard.keymap` (required since Phase 1 for `foot`).
  - On `LIBINPUT_EVENT_KEYBOARD_KEY`: update `xkb_state_update_key`, compute effective modifiers, check VT switch (`Ctrl+Alt+F1..F12`), check Sway `bindsym`/`bindcode` in active mode (unless `keyboard-shortcuts-inhibit` is active for the focused surface and binding is not `--inhibited`), else forward `wl_keyboard.key` + `wl_keyboard.modifiers`.
  - Arm/disarm compositor-side repeat timer via `std.sys.TimerHeap` for Sway bindings (clients handle their own repeat using `wl_keyboard.repeat_info`).
  // ref: owl/src/input.c:create_keymap_fd
  // ref: sway/sway/input/keyboard.c:handle_key_event
  // ref: sway/sway/input/keyboard.c:sway_keyboard_disarm_key_repeat
- **Pointer & cursors:**
  - Handle `POINTER_MOTION`, `POINTER_MOTION_ABSOLUTE`, `POINTER_BUTTON`, `POINTER_SCROLL_WHEEL`, `POINTER_SCROLL_FINGER`, `POINTER_SCROLL_CONTINUOUS`.
  - Always emit `zwp_relative_pointer_v1.relative_motion` before clamping/locking; enforce `zwp_pointer_constraints_v1` (locked/confined regions).
  - Load cursor theme via `libXcursor` (`XcursorLibraryLoadImage` with `XCURSOR_THEME` / `XCURSOR_SIZE` / Sway `seat * xcursor_theme`), cache GL textures per `(shape, scale)` for `wp_cursor_shape_v1` and compositor resize/move cursors.
  // ref: owl/src/input.c:handle_pointer_motion
  // ref: owl/src/cursor_shape.c:owl_set_cursor_theme

- **As built (`p3-input`):** the repeat timer is a `TimerHeap` slot, not an fd of its own.
  VT switching is checked before bindings, so that no binding can shadow it (Sway checks it after).
  `Ctrl+Alt` with the keys F1 to F12 also counts where the keymap has no `XF86Switch_VT` keysyms, as
  with `xkb_options srvrkeys:none` (Sway then does not switch). A repeating binding stops when
  anything but itself moves the focus, and a normal one at a lock (Sway lets both go on). Keyboards
  of different groups share no `--release` binding, and a client sees a key that two of them hold
  come up once the last lets go. A cursor shape needs the serial of the last `wl_pointer.enter`.
  If `libinput_resume` fails, input stays suspended until the seat is next enabled.
  `input` settings that are checked and then dropped, as they have no effect yet:
  `calibration_matrix`, `map_to_region`, `map_from_region`, `tool_mode`, `events toggle` and
  `xkb_switch_layout`. `GET_INPUTS` still answers `[]`, and there are
  no `input` events. Relative motion and constraints come with `pointer_constraints`, the
  `--inhibited` rule with `shortcuts_inhibit`, and drags, resizes and `focus_follows_mouse` with
  `p3-seat-ops`. Layer surfaces have to be added to `input.look` to get the pointer and touch.

### 1.5 Titlebars & Borders (`cairo` + `pangocairo` Texture Cache)

- **Shared font metrics (from Phase 1):** `font_height` and baseline are computed via `pangocairo` so `deco_rect.height` in `GET_TREE` is identical between headless (Phase 1–2) and bare-metal (Phase 3).
- **Titlebar texture caching (`src/render/titlebar.blood`):**
  - Solid borders (1–N px) and container backgrounds are drawn directly with `quad_rgba` (zero Cairo work).
  - Titlebar text (`focused`, `focused_inactive`, `unfocused`, `urgent`, tabbed/stacked headers) is rasterized into an offscreen `cairo_image_surface_create(CAIRO_FORMAT_ARGB32, ceil(w * scale), ceil(h * scale))` via `pango_cairo_create_context` + `pango_layout_set_ellipsize(PANGO_ELLIPSIZE_END)` and uploaded once to a `GL_TEXTURE_2D` cached on the container.
  - Cache key: `(title_hash, marks_hash, width_px, height_px, scale_120, color_state, font_gen)`. Re-rasterize only on cache miss; destroy GL texture on container destroy.
  // ref: sway/sway/sway_text_node.c:render_backing_buffer
  // ref: sway/sway/sway_text_node.c:text_calc_size

### 1.6 Simplifications vs. `wlroots` (and Vulkan/HDR Note)

| Subsystem | `wlroots` (~90k LOC) | `bloodward` (~5.5k LOC hw+render) | Rationale |
|---|---|---|---|
| **GPU topology** | Multi-GPU (`wlr_multi_backend` + cross-GPU DMA-BUF blit/copy) | **Single primary KMS GPU** (`card*`, `boot_vga=1` preferred) | Covers 99% of desktops/laptops; saves ~3k LOC of multi-DRM sync & blit paths. |
| **DRM plane allocation** | `libliftoff` multi-plane overlay & direct-scanout solver | **Primary plane composited**, or direct scanout of the one opaque DMA-BUF that is the whole picture, if `TEST_ONLY` takes it (`ScenePass.sole_buffer`). Never while locked or while a screen copy waits: a painted frame then replaces it, even if the scene is the same (`ScenePass.due`) | Avoids plane-state combinatorial explosion and driver-specific atomic bugs. |
| **Scene graph** | Generic `wlr_scene` retained tree with damage/addon hooks | **Direct painter's pass** over the Sway `SlotMap` tree + per-output `DamageRing` | One source of truth (the Sway tree); zero dual-tree synchronization bugs. |
| **Cursor rendering** | Hardware cursor plane + size-cap fallback + multi-GPU cursor sync | **GLES2 software cursor** composited last with damage rect | Eliminates AMD/Intel/Nvidia cursor-plane modifier quirks; ~100 LOC vs ~1.5k LOC. |
| **Software renderer** | Pixman CPU renderer + headless pixel readback | **Cut.** Headless mode is pure-geometry for IPC/oracle; bare-metal is GLES2-only. | Saves ~2.5k LOC; `sway-ipc-oracle` never reads headless pixels. |
| **Color & HDR** | `wlr_color_transform`, `lcms2`, Vulkan/GLES3 10-bit PQ/HLG | **Cut** (`color-management-v1` & `wp_color_representation_v1` out of scope) | Keeps renderer on lean GLES2. |

> **Vulkan / HDR Revisit Trigger:** Do **not** build a Vulkan renderer in Phase 3 (it adds ~4–6k LOC of descriptor/pipeline/swapchain boilerplate for zero gain on SDR desktops). Revisit Vulkan **only** if HDR (`color-management-v1` + 10-bit/16-bit floating-point scanout + `lcms2` ICC/PQ tone-mapping) becomes a top-level user priority in a future milestone, and only if the total codebase stays under the 35k LOC ceiling.

---

## 2. In-Scope Sway 1.12 Protocol Implementation Table

Core Wayland globals (`wl_compositor` v6, `wl_subcompositor` v1, `wl_shm` v2, `wl_seat` v9, `wl_output` v4, `wl_data_device_manager` v3 — XML: `wayland-server` `wayland.xml`) live in `src/wayland/` (`<= 4,000 LOC` cap, built in Phases 1–2).

The table below specifies all **23 extension protocol modules** (covering all 26 in-scope Sway 1.12 extension XMLs by grouping paired protocols) in `src/protocols/` with a combined hard cap of **`<= 5,000 LOC`** (excluding auto-generated `wlgen` bindings).

XML paths use `$WP` = `$(pkg-config --variable=pkgdatadir wayland-protocols)` (currently `wayland-protocols 1.50` in `flake.nix`) and `$WLR` = vendored XMLs from `wlroots/protocol/` into `protocols/`.

| # | Protocol (Version) | XML Source Path | Key Requests / Events | Reference Anchor (`owl` / `wlroots` / `sway`) | LOC Cap |
|---|---|---|---|---|---|
| 1 | `xdg-shell` (v5) | `$WP/stable/xdg-shell/xdg-shell.xml` | `get_xdg_surface`, `get_toplevel`, `get_popup`, `ack_configure`, `set_title/app_id/min_size/max_size/fullscreen/maximized`, `ping`/`pong`; `configure`, `close`, `configure_bounds` *(Sway 1.12: `SWAY_XDG_SHELL_VERSION 5`)* | `owl/src/owl.c`, `sway/sway/desktop/xdg_shell.c` | 620 |
| 2 | `wlr-layer-shell-unstable-v1` (v5) | `$WLR/wlr-layer-shell-unstable-v1.xml` | `get_layer_surface`, `set_size/anchor/exclusive_zone/margin/keyboard_interactivity/layer/exclusive_edge`, `ack_configure`, `get_popup`; `configure`, `closed` | `owl/src/owl.c:layer_shell_get_layer_surface`, `sway/sway/desktop/layer_shell.c:arrange_layers` | 320 |
| 3 | `xdg-output-unstable-v1` (v3) | `$WP/unstable/xdg-output/xdg-output-unstable-v1.xml` | `get_xdg_output`; `logical_position`, `logical_size`, `name`, `description`, `done` (suppressed on v3 after `wl_output.done`) | `owl/src/owl.c:xdg_output_send_state`, `wlroots/types/wlr_xdg_output_v1.c` | 110 |
| 4 | `xdg-decoration-unstable-v1` (v1) | `$WP/unstable/xdg-decoration/xdg-decoration-unstable-v1.xml` | `get_toplevel_decoration`, `set_mode`, `unset_mode`; `configure` (force `SERVER_SIDE` unless client-only) | `owl/src/owl.c`, `wlroots/types/wlr_xdg_decoration_v1.c` | 90 |
| 5 | `kde-server-decoration` (v1) | `$WLR/server-decoration.xml` | `create`, `request_mode`; `default_mode`, `mode` (always `SERVER`) | `owl/src/owl.c`, `wlroots/types/wlr_server_decoration.c` | 70 |
| 6 | `linux-dmabuf-v1` (v5) | `$WP/stable/linux-dmabuf/linux-dmabuf-v1.xml` | `create_params`, `add`, `create`/`create_immed`, `get_default_feedback`, `get_surface_feedback`; `format`, `modifier`, `main_device`, `format_table`, `tranche_*`, `done` | `owl/src/render.c:owl_dmabuf_import`, `wlroots/types/wlr_linux_dmabuf_v1.c` | 330 |
| 7 | `viewporter` (v1) | `$WP/stable/viewporter/viewporter.xml` | `get_viewport`, `set_source`, `set_destination` (double-buffered on `wl_surface.commit`; protocol errors on bad coords) | `owl/src/owl.c`, `wlroots/types/wlr_viewporter.c` | 130 |
| 8 | `fractional-scale-v1` (v1) | `$WP/staging/fractional-scale/fractional-scale-v1.xml` | `get_fractional_scale`; `preferred_scale` (scale * 120) | `owl/src/scale.c:manager_get_fractional_scale`, `wlroots/types/wlr_fractional_scale_v1.c` | 110 |
| 9 | `single-pixel-buffer-v1` (v1) | `$WP/staging/single-pixel-buffer/single-pixel-buffer-v1.xml` | `create_u32_rgba_buffer` (1x1 RGBA32 buffer rendered directly via `quad_rgba`, zero GL texture) | `wlroots/types/wlr_single_pixel_buffer_v1.c` | 80 |
| 10 | `cursor-shape-v1` (v2) | `$WP/staging/cursor-shape/cursor-shape-v1.xml` | `get_pointer`, `set_shape` (validate serial & focused client; map enum to Xcursor name) | `owl/src/cursor_shape.c:device_set_shape`, `wlroots/types/wlr_cursor_shape_v1.c` | 160 |
| 11 | `wlr-foreign-toplevel-management-unstable-v1` (v3) | `$WLR/wlr-foreign-toplevel-management-unstable-v1.xml` | `activate`, `close`, `set_maximized/minimized/fullscreen`; `toplevel`, `title`, `app_id`, `output_enter/leave`, `state`, `done`, `closed` *(oracle-tested)* | `owl/src/foreign_toplevel.c:handle_send_full`, `wlroots/types/wlr_foreign_toplevel_management_v1.c` | 240 |
| 12 | `wlr-output-management-unstable-v1` (v4) | `$WLR/wlr-output-management-unstable-v1.xml` | `create_configuration`, `enable_head`/`disable_head`, `set_mode/custom_mode/position/transform/scale/adaptive_sync`, `apply`/`test`; `head`, `mode`, `done`, `succeeded`/`failed`/`cancelled` | `wlroots/types/wlr_output_management_v1.c:head_create`, `sway/sway/desktop/output.c:output_manager_apply` | 380 |
| 13 | `wlr-output-power-management-unstable-v1` (v1) | `$WLR/wlr-output-power-management-unstable-v1.xml` | `get_output_power`, `set_mode` (`off`/`on`); `mode`, `failed` | `wlroots/types/wlr_output_power_management_v1.c:output_power_handle_set_mode` | 110 |
| 14 | `wlr-gamma-control-unstable-v1` (v1) | `$WLR/wlr-gamma-control-unstable-v1.xml` | `get_gamma_control`, `set_gamma(fd)`; `gamma_size`, `failed` | `wlroots/types/wlr_gamma_control_v1.c:gamma_control_handle_set_gamma` | 170 |
| 15 | `wlr-screencopy-unstable-v1` (v3) | `$WLR/wlr-screencopy-unstable-v1.xml` | `capture_output`, `capture_output_region`, `copy`, `copy_with_damage`; `buffer`, `linux_dmabuf`, `buffer_done`, `flags`, `damage`, `ready`, `failed` | `owl/src/render.c:owl_screencopy_do_copy`, `wlroots/types/wlr_screencopy_v1.c:screencopy_damage_accumulate` | 300 |
| 16 | `ext-session-lock-v1` (v1) | `$WP/staging/ext-session-lock/ext-session-lock-v1.xml` | `lock`, `get_lock_surface`, `unlock_and_destroy`, `ack_configure`; `locked`, `finished`, `configure` | `wlroots/types/wlr_session_lock_v1.c:lock_surface_role_commit`, `owl/src/owl.c` | 220 |
| 17 | `ext-idle-notify-v1` (v2) + `idle-inhibit-unstable-v1` (v1) | `$WP/staging/ext-idle-notify/ext-idle-notify-v1.xml` & `$WP/unstable/idle-inhibit/idle-inhibit-unstable-v1.xml` | `get_idle_notification`, `get_input_idle_notification`, `create_inhibitor`; `idled`, `resumed` | `owl/src/idle.c:owl_idle_notify_activity`, `sway/sway/desktop/idle_inhibit_v1.c:sway_idle_inhibit_v1_is_active` | 190 |
| 18 | `wp-primary-selection-unstable-v1` (v1) | `$WP/unstable/primary-selection/primary-selection-unstable-v1.xml` | `create_source`, `get_device`, `offer`, `set_selection`, `receive`; `data_offer`, `selection`, `send`, `cancelled` | `owl/src/owl.c`, `wlroots/types/wlr_primary_selection_v1.c` | 170 |
| 19 | `wlr-data-control-unstable-v1` (v2) + `ext-data-control-v1` (v1) | `$WLR/wlr-data-control-unstable-v1.xml` & `$WP/staging/ext-data-control/ext-data-control-v1.xml` | `create_data_source`, `get_data_device`, `set_selection`, `set_primary_selection`, `receive`; `data_offer`, `selection`, `primary_selection`, `finished` | `owl/src/data_control.c:device_send_selection`, `wlroots/types/wlr_ext_data_control_v1.c` | 240 |
| 20 | `xdg-activation-v1` (v1) | `$WP/staging/xdg-activation/xdg-activation-v1.xml` | `get_activation_token`, `set_serial/app_id/surface`, `commit`, `activate`; `done` | `owl/src/activation.c:activation_activate`, `wlroots/types/wlr_xdg_activation_v1.c` | 130 |
| 21 | `presentation-time` (v2) | `$WP/stable/presentation-time/presentation-time.xml` | `feedback(surface, callback)`; `clock_id`, `sync_output`, `presented(tv_sec_hi/lo, tv_nsec, refresh, seq_hi/lo, flags)`, `discarded` | `wlroots/types/wlr_presentation_time.c:feedback_resource_send_presented` | 130 |
| 22 | `relative-pointer-unstable-v1` (v1) + `pointer-constraints-unstable-v1` (v1) | `$WP/unstable/relative-pointer/relative-pointer-unstable-v1.xml` & `$WP/unstable/pointer-constraints/pointer-constraints-unstable-v1.xml` | `get_relative_pointer`, `lock_pointer`, `confine_pointer`, `set_cursor_position_hint`, `set_region`; `relative_motion`, `locked`/`unlocked`, `confined`/`unconfined` | `owl/src/pointer_constraints.c:owl_relative_pointer_send`, `wlroots/types/wlr_pointer_constraints_v1.c` | 240 |
| 23 | `keyboard-shortcuts-inhibit-unstable-v1` (v1) | `$WP/unstable/keyboard-shortcuts-inhibit/keyboard-shortcuts-inhibit-unstable-v1.xml` | `inhibit_shortcuts(surface, seat)`; `active`, `inactive` (protocol error `already_inhibited` if duplicate `(surface, seat)`) | `wlroots/types/wlr_keyboard_shortcuts_inhibit_v1.c:manager_handle_inhibit_shortcuts` | 100 |
| | **Total (`src/protocols/`)** | **26 XMLs in 23 modules** | | | **4,640 (`<= 5,000` cap)** |

*(Note: `xdg-shell` and `wlr-foreign-toplevel-management-unstable-v1` are built in Phases 1–2 as part of the headless/oracle bring-up; the remaining 21 modules totaling 3,780 LOC are completed in Phase 3, keeping `src/protocols/` strictly under the 5,000 LOC cap.)*

### 2.1 Critical Sway-Exact Edge Cases (Triangulated from `wlroots` & `sway`)

1. **`wlr-output-management-unstable-v1`:**
   - Every configuration carries the `serial` from the latest `done` event. If `config.serial != manager.serial`, immediately send `cancelled` without applying (`kanshi` retries on `cancelled`).
   - Reject duplicate `enable_head`/`disable_head` on the same head with `already_configured`.
   - `test` runs `DRM_MODE_ATOMIC_TEST_ONLY` (or legacy capability check) and sends `succeeded`/`failed` without mutating state.
   // ref: wlroots/types/wlr_output_management_v1.c:config_head_create
   // ref: sway/sway/desktop/output.c:output_manager_apply

2. **`wlr-output-power-management-unstable-v1`:**
   - Setting `mode = off` disables the CRTC (`ACTIVE=0` in atomic, `DRM_MODE_DPMS_OFF` in legacy) while **keeping** the output in the logical workspace layout (do not destroy workspaces or move windows when DPMS turns off!).
   - If the output is disconnected while a power resource is bound, send `failed`.
   // ref: wlroots/types/wlr_output_power_management_v1.c:output_power_handle_set_mode

3. **`wlr-gamma-control-unstable-v1`:**
   - **Exclusive ownership:** Only **one** client may hold a `zwlr_gamma_control_v1` per output. If a second client binds for the same output, immediately send `failed` to the new client (do not disrupt the existing `wlsunset`/`gammastep`).
   - Validate `fd` size equals `3 * gamma_size * sizeof(u16)` (`fstat` + `pread` into bounded buffer, never `mmap` untrusted client fd without `SIGBUS` protection; `pread` avoids `SIGBUS` entirely).
   - When the controlling client disconnects or destroys the resource, **restore the identity linear gamma ramp** on the CRTC.
   // ref: wlroots/types/wlr_gamma_control_v1.c:gamma_control_handle_set_gamma

4. **`wlr-screencopy-unstable-v1`:**
   - `copy_with_damage` must wait until the target output actually has non-empty damage (or a new frame) before copying, accumulating per-client damage across frames since the client's previous capture.
   - Support both `wl_shm` (`glReadPixels` into mapped SHM buffer) and `linux_dmabuf` (`glCopyTexImage2D` + textured quad drawn into an FBO bound to the client DMA-BUF `EGLImage`, per `owl/src/render.c:1165` — do not use `glBlitFramebuffer`, which is not core GLES2) so both `grim` and `xdg-desktop-portal-wlr` work.
   - If session is locked (`ext-session-lock-v1`), either send `failed` or copy only the lock screen—never leak unlocked desktop pixels. [PLAN](../PLAN.md) §3.4 picks `failed`, checked again at copy time so a waiting `copy_with_damage` fails too.
   // ref: wlroots/types/wlr_screencopy_v1.c:screencopy_damage_accumulate
   // ref: owl/src/render.c:screencopy_copy_shm
   // ref: owl/src/render.c:screencopy_copy_dmabuf

5. **`ext-session-lock-v1`:**
   - If a lock is already active when another client calls `lock`, immediately send `finished` to the second client.
   - **Crash safety:** If the locking client dies *without* calling `unlock_and_destroy`, the session MUST remain locked (solid **red** `#FF0000` fallback screen per `sway/lock.c:249`, input blocked) until a new lock client connects and unlocks cleanly—never silently unlock on client crash!
   - Lock surfaces receive `configure(width, height)` matching the output's logical size; client must `ack_configure` and commit a buffer matching `(width, height)` (protocol error otherwise). Send `locked` only after the compositor has blanked/locked all outputs.
   - **Shared state:** rendering, input, screencopy and this module read one `LockGate` (`src/wayland/lock_gate.blood`, from `p3-ffi-hw`). Only this module changes its phase, and it does so first when it accepts a `lock`, so no normal frame, input or capture is admitted after that point. PLAN §3.4 lists each unit's part.
   // ref: wlroots/types/wlr_session_lock_v1.c:lock_surface_role_commit
   // ref: wlroots/types/wlr_session_lock_v1.c:lock_surface_handle_ack_configure

6. **`presentation-time`:**
   - Advertise `CLOCK_MONOTONIC` (matching `DRM_CAP_TIMESTAMP_MONOTONIC`).
   - Feedback resources attached on `wl_surface.commit` move from `pending` → `committed` → `presented` on the next page-flip of the output where the surface was composited; if the surface is overwritten by a newer commit or unmapped before scanout, emit `discarded` and destroy the feedback resource.
   // ref: wlroots/types/wlr_presentation_time.c:feedback_resource_send_presented
   // ref: wlroots/types/wlr_presentation_time.c:feedback_resource_send_discarded

7. **`keyboard-shortcuts-inhibit-unstable-v1`:**
   - Enforce protocol error `already_inhibited` if the same `(surface, seat)` already has an active inhibitor.
   - Activate automatically when the surface gains keyboard focus (sending `active`), deactivate on focus loss (`inactive`).
   - Respect Sway's `shortcuts_inhibitor enable|disable` seat/window command and `--inhibited` binding flag.
   // ref: wlroots/types/wlr_keyboard_shortcuts_inhibit_v1.c:manager_handle_inhibit_shortcuts
   // ref: wlroots/types/wlr_keyboard_shortcuts_inhibit_v1.c:wlr_keyboard_shortcuts_inhibitor_v1_activate

---

## 3. Phase 4 Native `Xwayland` (`src/xwayland/`, Cap `<= 3,000 LOC`)

Phase 4 native `Xwayland` is a **committed Phase 4 milestone** (unlocking real X11 `class`/`instance`/`role`/`window_id` parity and the 242-file i3 X11 test suite), subject to staying under the **35,000 LOC** total budget. All required C libraries (`libxcb` including `libxcb-xfixes`, `xcbutilwm` [`xcb-icccm` + `xcb-ewmh`], `xcbutilerrors`, `xcbutilrenderutil`, `xwayland`) are already present in `flake.nix`.

Minimalism benchmark: `owl/src/xwayland.c` implements rootless Xwayland + XWM + DPI scaling in **1,269 LOC**.

### 3.1 Process Lifecycle & Socket Setup (`src/xwayland/server.blood`)

- Create two listening X11 sockets for the first free display `:N` (`/tmp/.X11-unix/X<N>` + abstract `@/tmp/.X11-unix/X<N>`), and **immediately** export `DISPLAY=:<N>` to child processes as soon as the listening sockets are bound (matching `sway/server.c:800` — never wait for `-displayfd`, which would deadlock lazy-start mode because no child would see `DISPLAY` to trigger the first connection).
- Honor Sway config `xwayland enable | disable | force`:
  - `enable` (default): register the X11 listening sockets in `std.sys.Poll` and lazy-spawn `Xwayland` on the first incoming client connection (`POLLIN`).
  - `force`: spawn `Xwayland` eagerly at boot.
  - `disable`: do not bind sockets or export `DISPLAY`.
- On spawn: create a `socketpair(AF_UNIX, SOCK_STREAM)` for the dedicated Wayland client (`wl_client_create`), a `socketpair` for the XWM `xcb_connect_to_fd`, and a `pipe` for `-displayfd`, then exec `Xwayland :<N> -rootless -wm <wm_fd> -listenfd <unix_fd> -listenfd <abs_fd> -displayfd <disp_fd> -nolisten tcp` with `WAYLAND_SOCKET=<wl_fd>`. In lazy mode, append `-terminate 10`.
- Register `disp_fd` in `std.sys.Poll`; once `Xwayland` writes `<N>\n`, initialize the `xcb` connection (`xcb_connect_to_fd`), intern ICCCM/EWMH/Wayland atoms, register `xcb_get_file_descriptor` in `std.sys.Poll`, and set `SubstructureRedirect | SubstructureNotify` on the root window.
// ref: sway/sway/server.c:800
// ref: wlroots/xwayland/server.c
// ref: owl/src/xwayland.c:handle_xcb_event

The launch mode is fixed for the session, matching Sway. The launcher uses glibc
`pidfd_spawnp` so a child can be stopped by identity. The compositor resets
`SIGCHLD` to `SIG_DFL` without `SA_NOCLDWAIT` and uses `signalfd` and `waitid` to
reap detached `exec` children without losing Xwayland’s exit status.

Reclaim only regular locks owned by the compositor’s effective UID with a valid
PID that returns `ESRCH`. Serialize reclaimers and recheck the lock’s inode
before unlinking it. Remove a stale pathname socket only after acquiring both
the replacement lock and the abstract socket; leave busy or unverified slots alone.

After `-displayfd` reports the display, the WM must claim `WM_S0` before Xwayland
will accept X11 connections. In lazy mode, negotiate XFixes and set the WM’s
client disconnect mode to `TERMINATE` when XFixes 6 or newer is available, so
the WM connection does not prevent the idle exit. A normal exit after readiness
keeps the display reserved for the next client without charging the crash retry
budget; a pre-readiness exit counts as a startup failure even with status 0.

### 3.2 The `WL_SURFACE_SERIAL` / `WL_SURFACE_ID` Race Pitfall (CRITICAL)

Modern `Xwayland` pairs X11 windows with `wl_surface`s via **`xwayland-shell-v1`** (`$WP/staging/xwayland-shell/xwayland-shell-v1.xml`, `xwayland_surface_v1.set_serial(lo, hi)`) + X11 `ClientMessage` **`WL_SURFACE_SERIAL`**, with legacy fallback to **`WL_SURFACE_ID`**.

**The Race:** The X11 socket (`xcb`) and Wayland socket (`libwayland-server`) have **no cross-socket ordering guarantee**. Three orderings happen in the wild:
1. `WL_SURFACE_SERIAL` arrives on X11 *before* `xwayland_surface_v1.set_serial` + `wl_surface.commit` on Wayland.
2. `set_serial` + `wl_surface.commit` (with buffer already attached!) arrives on Wayland *before* `WL_SURFACE_SERIAL` arrives on X11.
3. Legacy `WL_SURFACE_ID` arrives on X11 *before* `wl_compositor.create_surface` is processed on Wayland.

**Mandatory Pairing State Machine (`src/xwayland/shell.blood`):**
- Maintain three small maps:
  - `pending_by_serial: Map<u64, X11WindowId>` (X11 `WL_SURFACE_SERIAL` arrived first)
  - `surfaces_by_serial: Map<u64, SurfaceId>` (Wayland `set_serial` committed first)
  - `pending_by_wl_id: Map<u32, X11WindowId>` (legacy X11 `WL_SURFACE_ID` arrived before `wl_surface`)
- **Modern `WL_SURFACE_SERIAL` path:**
  - On `xwayland_surface_v1.set_serial(lo, hi)` + `wl_surface.commit`: compute `serial = (hi << 32) | lo`. If `pending_by_serial.remove(serial)` hits, pair immediately; otherwise insert into `surfaces_by_serial`.
  - On X11 `ClientMessage(WL_SURFACE_SERIAL)`: compute `serial = (data32[1] << 32) | data32[0]`. If `surfaces_by_serial.remove(serial)` hits, pair immediately; otherwise insert into `pending_by_serial`.
- **Legacy `WL_SURFACE_ID` path:**
  - On X11 `ClientMessage(WL_SURFACE_ID)`: look up `wl_client_get_object(xwayland_client, data32[0])`. If the `wl_surface` already exists, pair immediately; otherwise insert `(data32[0] -> xwindow_id)` into `pending_by_wl_id`.
  - On `wl_compositor.create_surface` for `xwayland_client`: check `pending_by_wl_id.remove(wl_resource_get_id(surface_res))`; if it hits, pair immediately.
- **Stale entry cleanup:**
  - On X11 `XCB_UNMAP_NOTIFY` **and** `XCB_DESTROY_NOTIFY`, dissociate the window: drop its surface association if it has one, and remove any pending entry for it from `pending_by_serial` and `pending_by_wl_id`, even if it never paired. A remap sends a new pairing message; a stale entry could otherwise claim a later surface.
  - On `wl_surface` destroy, paired or not, remove its entry from `surfaces_by_serial`, and if it has an X11 association, unmap the view and clear the association on **both** sides. The X11 window survives and may pair with a new surface later.
  - On `xwayland_surface_v1` destroy while the `wl_surface` lives, remove a still-unpaired entry from `surfaces_by_serial`. Leave an existing association alone: the protocol says it is unaffected.
- **Map rule:** A view maps when three things hold: it is paired, `surface.has_buffer` is true, and the X11 window is **map-eligible**. A window becomes map-eligible when the XWM grants its `XCB_MAP_REQUEST`, or on `XCB_MAP_NOTIFY` if it is override-redirect, and stops being so on `XCB_UNMAP_NOTIFY` or `XCB_DESTROY_NOTIFY`. Check the rule after every event that can make one of the three true; a buffered surface alone never maps a window.
- **Late-buffer check on pair:** So immediately after pairing `(xwindow, surface)`, if the surface already has a buffer (case #2) and the window is map-eligible, **map the view immediately** without waiting for a second Wayland commit—otherwise fast-starting X11 windows (especially in the i3 test suite!) hang invisibly forever.
// ref: wlroots/xwayland/xwm.c:xwm_handle_surface_serial_message
// ref: wlroots/xwayland/xwm.c:xwayland_surface_associate
// ref: wlroots/xwayland/xwm.c:xwayland_surface_dissociate
// ref: wlroots/xwayland/xwm.c:xwm_handle_unmap_notify
// ref: wlroots/xwayland/shell.c:xwl_surface_handle_set_serial

### 3.3 X11 Window Identity, IPC Parity & i3 Test Suite Unlock

To pass Sway's criteria engine and unlock the 242-file i3 X11 test suite, `src/xwayland/xwm.blood` reads and updates the following X11 properties on map and `XCB_PROPERTY_NOTIFY`. It decodes them itself, from core `xcb_get_property` replies that it polls for (`xcb_poll_for_reply`), so a hung Xwayland never blocks the event loop on one. Nor does it on a request: nothing is sent or flushed while the socket is full, and an Xwayland that leaves it full for 10 seconds is killed and replaced:

| X11 Property / Atom | Sway `GET_TREE` JSON Field | Sway Criteria Key | Notes |
|---|---|---|---|
| `xcb_window_t` (`window`) | `window: u32` (top-level node field) | `[id=<n>]` | Non-null only for Xwayland views |
| `WM_CLASS` (2nd string) | `window_properties.class` | `[class="..."]` | Parsed via `xcb_icccm_get_wm_class_from_reply` |
| `WM_CLASS` (1st string) | `window_properties.instance` | `[instance="..."]` | Instance name |
| `_NET_WM_NAME` / `WM_NAME` | `name` & `window_properties.title` | `[title="..."]` | Prefer UTF-8 `_NET_WM_NAME`, fallback `WM_NAME` |
| `WM_TRANSIENT_FOR` | `window_properties.transient_for` | *(floating trigger)* | **Always present** in `window_properties` (`null` if 0, matching i3/Sway) |
| `WM_WINDOW_ROLE` | `window_properties.window_role` | `[window_role="..."]` | Omit if unset |
| `_NET_WM_WINDOW_TYPE` | `window_properties.window_type` | `[window_type="..."]` | Map atom to `"normal"`, `"dialog"`, `"utility"`, `"toolbar"`, `"splash"`, `"menu"`, `"dropdown_menu"`, `"popup_menu"`, `"tooltip"`, `"notification"` |
| `WM_NORMAL_HINTS` | *(min/max size constraints)* | — | Fixed-size (`min == max`) dialogs auto-float |
| `_MOTIF_WM_HINTS` | *(border/CSD hint)* | — | Honors `MWM_HINTS_DECORATIONS` |
| `WM_HINTS` | `urgent` (`XUrgencyHint`) | `[urgent=latest\|oldest]` | Triggers `window::urgent` IPC event |
| `_NET_WM_STATE` | `fullscreen_mode`, `floating` | — | Handle `_NET_WM_STATE_FULLSCREEN`, `_NET_WM_STATE_MODAL`, `_NET_WM_STATE_DEMANDS_ATTENTION` |

// ref: sway/sway/ipc-json.c:ipc_json_describe_view
// ref: sway/sway/desktop/xwayland.c:get_string_prop
// ref: sway/sway/desktop/xwayland.c:wants_floating
// ref: owl/src/xwayland.c:xwindow_update_class

### 3.4 Override-Redirect, Scaling & Clipboard Bridge

- **Override-redirect (`override_redirect == 1`):** Never insert into the Sway tiling tree; render as unmanaged floating overlay at its X11 `(x, y)` coordinates (menus, tooltips, dmenu, dropdowns), raising above tiled/floating views.
  // ref: sway/sway/desktop/xwayland.c:create_unmanaged
- **DPI / Fractional scale:** Set `Xft.dpi` on `RESOURCE_MANAGER` when outputs change; map between logical layout coordinates and X11 coordinates cleanly.
  // ref: owl/src/xwayland.c:xwm_update_dpi
- **ICCCM close & focus:** Send `WM_DELETE_WINDOW` if supported in `WM_PROTOCOLS`, else `xcb_kill_client`. Update `_NET_ACTIVE_WINDOW` and `xcb_set_input_focus` on focus change.
  // ref: owl/src/xwayland.c:owl_xwayland_window_close
  // ref: owl/src/xwayland.c:owl_xwayland_window_focus
- **Clipboard bridge:** XFixes tracks `CLIPBOARD` and `PRIMARY`; the proxy offers byte-oriented MIME targets through `wl_data_device`, primary selection and both data-control protocols. Each board can have one incoming conversion; the WM serves one outgoing request at a time. Transfers (including INCR) are limited to 1 MiB and five seconds. A lock rejects requests, hides imported offers and cancels transfers, including when the X socket is stalled. This does not interpose on transfers between two clients of the same X server. `MULTIPLE` and legacy text transcoding are out of scope.
- **Window polish:** Use XRes for the reported PID if `_NET_WM_PID` is absent. Publish one root DPI (`96 ×` the largest enabled output scale, rounded), without changing the logical X geometry. Fit floating map, client resize requests and interactive resize to the ICCCM size hints; the tiling layout still controls tiled clients. Honor Motif CSD on floating windows using the same frame policy as Wayland clients.

---

## 4. Hard Verification Gates (LOC, Binary, RSS, CPU, Profile & Bench)

Every Phase 3 and Phase 4 milestone MUST pass all six gates below before landing. Gate 6 covers the benchmarks that have landed by then; its table says which. All Blood commands are verified against `blood 0.0.30`.

### Gate 1 — LOC Ceiling (Hard Fail)

| Metric | Hard Ceiling | Verification Command |
|---|---|---|
| **Total codebase** (`src/**/*.blood` + `src/ffi/shim.c`, excl. generated `wlgen` bindings) | **`<= 35,000 LOC`** | `wc -l src/ffi/shim.c $(find src -name '*.blood' ! -path 'src/protocols/gen/*')` |
| **C trampoline** (`src/ffi/shim.c`) | **`<= 400 LOC`** | `wc -l src/ffi/shim.c` |
| **Phase 3 hw + render** (`src/backend/` + `src/render/`) | **`<= 6,000 LOC`** | `wc -l $(find src/backend src/render -name '*.blood')` |
| **Phase 3 protocols** (`src/protocols/` excl. `gen/`) | **`<= 5,000 LOC`** | `wc -l $(find src/protocols -name '*.blood' ! -path 'src/protocols/gen/*')` |
| **Phase 4 Xwayland** (`src/xwayland/`) | **`<= 3,000 LOC`** | `wc -l $(find src/xwayland -name '*.blood')` |

### Gate 2 — Binary Size (`--opt 3 --lto thin` & `--opt s`)

Build both speed-optimized and size-optimized release binaries inside `nix develop`:

```bash
mkdir -p build
blood build bloodward.main --opt 3 --lto thin -o build/bloodward-o3
blood build bloodward.main --opt s --lto thin -o build/bloodward-os
strip -o build/bloodward-o3.stripped build/bloodward-o3
strip -o build/bloodward-os.stripped build/bloodward-os
stat -c '%n: %s bytes' build/bloodward-o3.stripped build/bloodward-os.stripped
size build/bloodward-o3.stripped build/bloodward-os.stripped
```

- **Targets:**
  - `bloodward-o3.stripped` (`--opt 3 --lto thin`): **`<= 4.0 MiB`**
  - `bloodward-os.stripped` (`--opt s --lto thin`): **`<= 3.0 MiB`**
- Track binary size delta in CI/PR notes; any single unit increasing stripped size by `> 250 KiB` requires justification.

### Gate 3 — RSS & Private Dirty Memory Budget

Measure resident memory via `/proc/$PID/smaps_rollup` (`Private_Dirty`, `Pss`) and `/proc/$PID/status` (`VmRSS`, `VmHWM`). Because linking `pangocairo`/Mesa/GL/input/xcb pulls in ~16–19 MiB of shared library mappings before any compositor allocations occur, **primary gating is on `Private_Dirty`** alongside realistic `VmRSS` ceilings:

| Scenario | Hard Budget (`Private_Dirty` / `VmRSS`) | Measurement Command |
|---|---|---|
| Headless idle (1 output, 0 windows) | **`Private_Dirty <= 6 MiB`**, **`VmRSS <= 28 MiB`** | `grep -E '^(Pss|Private_Dirty):' /proc/$PID/smaps_rollup && grep -E '^(VmRSS|VmHWM):' /proc/$PID/status` |
| Headless 50 tiled windows + 100 IPC queries | **`Private_Dirty <= 12 MiB`**, **`VmRSS <= 35 MiB`** | same, after steady-state settle |
| Bare-metal DRM/GLES2 idle (1x 1080p/4K output) | **`Private_Dirty <= 16 MiB`**, **`VmRSS <= 48 MiB`** | same (includes Mesa/Pango/fontconfig shared mappings) |
| Bare-metal 50 tiled windows + titlebars | **`Private_Dirty <= 35 MiB`**, **`VmRSS <= 70 MiB`** | same |
| Leak check (open/close 200 windows) | **`<= 1%` `Private_Dirty` & `VmRSS` drift** | compare `Private_Dirty` and `VmRSS` before/after 200 map+unmap cycles |

### Gate 4 — CPU & Zero Idle Wakeups

- **Idle wakeup budget:** **`0` wakeups/sec** when idle (no clients animating, no pending frame callbacks, no repeat/idle-notify timer due).
  - Measure a 10-second window **after a settle point**, launching `bloodward` under `strace -ttt`. Do **not** use `strace -p "$PID"` (it fails with `EPERM` under Linux `kernel.yama.ptrace_scope = 1`) or `strace -c` (its totals include startup calls). `p0-build` adds `strace` to `flake.nix`. Run from the repository root with `bash`, after the Gate 2 build:
    ```bash
    set -u
    fail() { echo "idle gate: $*" >&2; exit 1; }
    bin=./build/bloodward-o3
    [ -x "$bin" ] || fail "$bin is missing"
    d=$(mktemp -d); tracer=
    trap '[ -z "$tracer" ] || pkill -KILL -P "$tracer"; rm -rf "$d"' EXIT
    : > "$d/config"
    XDG_RUNTIME_DIR="$d" SWAYSOCK="$d/ipc" WLR_BACKENDS=headless \
      strace -f -ttt -T -o "$d/trace" -e trace=epoll_wait,epoll_pwait,epoll_pwait2,ppoll,poll \
      "$bin" -c "$d/config" & tracer=$!

    for _ in $(seq 100); do [ -S "$d/ipc" ] && break; sleep 0.1; done
    [ -S "$d/ipc" ] || fail "SWAYSOCK did not appear within 10 s"
    pid=$(pgrep -o -P "$tracer") || fail "the compositor exited at startup"
    ticks() { awk '{ print $14 + $15 }' "/proc/$pid/stat"; }   # user + system, 10 ms each

    sleep 3                                                    # settle
    c0=$(ticks) || fail "the compositor died while settling"
    t0=$(date +%s.%N); sleep 10; t1=$(date +%s.%N)
    c1=$(ticks) || fail "the compositor died during the sample"
    echo "lifetime %CPU: $(ps -o %cpu= -p "$pid"); ticks in window: $((c1 - c0))"

    kill -TERM "$pid"; wait "$tracer"; rc=$?; tracer=
    [ "$rc" -eq 0 ] || fail "the compositor exited $rc on SIGTERM"
    # Fields: pid, syscall entry time, call, ..., <duration>
    awk -v p="$pid" -v a="$t0" -v b="$t1" '
      $1 == p && / resumed>/ { if (start && !end) end = $2; next }
      $3 ~ /^(epoll_|p?poll)/ {
        polls++
        if ($2 > a && $2 < b) wakeups++
        if ($1 == p && $2 <= a) { start = $2; end = $NF ~ /^<[0-9.]+>$/ ? $2 + substr($NF, 2) : 0 }
      }
      END {
        blocked = start && end >= b
        printf "polls %d, started in window %d, blocked throughout: %s\n", polls, wakeups, blocked ? "yes" : "no"
        exit !(polls && !wakeups && blocked)
      }' "$d/trace" || fail "the compositor did not stay blocked in one poll call"
    [ "$((c1 - c0))" -eq 0 ] || fail "CPU was used while idle"
    echo "idle gate: pass"
    ```
  - Pass criteria, all required: the binary exists; `SWAYSOCK` appears; the compositor is alive at the end of the window and exits 0 on `SIGTERM`; **one** poll call starts before the window and is still blocked when it ends; **0** poll calls start inside it; and CPU use inside it is below 0.1%, which over 10 s means no scheduler tick.
  - CPU is read before the compositor is stopped. The script prints `ps -o %cpu=` for the record but does not gate on it: that figure averages over the whole process lifetime, so startup work alone can push it past 0.1%.
- **Frame time budget (60/120/144 Hz bare-metal):** Compositor CPU time per frame (damage union + painter's pass + DRM atomic submit) **`<= 1.0 ms`** p99 on a 10-window workspace.

### Gate 5 — `blood profile` Allocation, Trap & Regression Gates

All flags verified against `blood 0.0.30` (`blood guide perf` & `blood profile --help`). Note that `blood profile` requires a **qualified definition name** (here `bloodward.main`: `src/main.blood` declares `namespace bloodward`, so its `main` function has that name) for `--alloc`, `--static`, `--save`, `--compare`, and `--lines` — only `--prove` accepts a file path, and `--prove` checks BIR only (it cannot be combined with `--static`).

1. **Hot-path allocation & leak audit:**
   ```bash
   blood profile bloodward.main --alloc --heap-live --no-checksum -- --self-test-layout-1000
   ```
   - Pass criteria: zero unexpected live heap objects at clean shutdown (`--heap-live`); steady-state layout/command loop allocations stay flat (arena-backed).
2. **Static trap & BIR bounds-check proof audit (two separate commands):**
   ```bash
   blood profile bloodward.main --static
   blood profile src/main.blood --prove
   ```
   - Pass criteria: zero unproved bounds traps inside inner damage-rect / tree-traversal loops.
3. **Baseline regression gate (exits `2` on instruction/allocation/copy increase):**
   ```bash
   blood profile bloodward.main --release --no-checksum --save phase3-baseline -- --self-test-layout-1000
   blood profile bloodward.main --release --no-checksum --compare phase3-baseline -- --self-test-layout-1000
   ```
4. **Hot-spot line sampling (optional — requires `linuxPackages.perf`, not in `flake.nix` by default):**
   ```bash
   blood profile bloodward.main --release --lines --no-checksum -- --self-test-layout-1000
   ```

### Gate 6 — Pure-Function `blood bench` & `@budget` Gates

Because `blood 0.0.30` `blood bench` rejects any benchmark declaring `needs` services (`unsupported_service_needs`, exit 1), all hot-path kernels are structured as pure functions (`pub fn bench_*(mut b: std.perf.Bencher) -> u64`) with private `@budget(max_heap_allocs: 0, max_buffer_copies: 0)` test wrappers where applicable:

| Benchmark (`bench_*`) | Required from | File (owner) | Pure Kernel Tested | Target Budget |
|---|---|---|---|---|
| `bench_tree_layout_50` | Phase 2 | `benches/core.blood` (`p2-gate`) | Full recursive arrange of 50-container workspace | `< 15 µs/iter` |
| `bench_damage_ring_union` | Phase 3 | `benches/hw_perf.blood` (`p3-gles2-render`) | Union + coalesce 32 surface damage rects | `< 1 µs/iter`, `0` heap allocs |
| `bench_cmd_parse_criteria` | Phase 2 | `benches/core.blood` (`p2-gate`) | Tokenize + parse Sway `[app_id=... title=...] move container to workspace 3` | `< 5 µs/iter` |
| `bench_ipc_get_tree_json` | Phase 2 | `benches/core.blood` (`p2-gate`) | Serialize 50-container `GET_TREE` JSON into reusable `std.bytes.Bytes` | `< 80 µs/iter` |
| `bench_x11_serial_pair` | Phase 4 | `benches/xwl.blood` (`p4-xwayland-core`) | Hash lookup + pair 64-bit `WL_SURFACE_SERIAL` table | `< 100 ns/iter` |

Each phase's gate requires only the rows for that phase and earlier. Verification command, which runs every benchmark that has landed:
```bash
blood bench --samples 50 --save phase3-bench
# On subsequent commits:
blood bench --samples 50 --compare phase3-bench
```

---

## 5. Implementation `mu3` Coding Units (Phases 3–4)

Each unit is sized for a single focused sub-agent turn, with explicit file ownership, LOC caps, dependencies, and verification commands.

| Unit ID | Depends On | Files Owned | LOC Cap | Verification |
|---|---|---|---|---|
| `p3-ffi-hw` | Phase 2 | `src/ffi/{libseat,libdrm,gbm,egl,gles2,libinput,udev,display_info,cairo,xcursor}.blood` *(reuses Phase 1–2 `src/ffi/pango.blood`)*, `src/ffi/shim.c` (keep total `<= 400`), `src/wayland/lock_gate.blood`, `package.blood` | 960 | `blood check`, `wc -l src/ffi/shim.c <= 400` |
| `p3-seat-drm` | `p3-ffi-hw` | `src/backend/seat.blood`, `src/backend/drm.blood`, `src/backend/edid.blood` | 1,600 | `blood test` (pure EDID/CRTC-match/damage tests) + TTY smoke boot |
| `p3-gles2-render` | `p3-seat-drm` | `src/render/{egl,gles2,dmabuf,shm_upload,damage,titlebar,cursor}.blood`, `benches/hw_perf.blood` | 1,900 + 40 bench | `blood test` (`bench_damage_ring_union` + `@budget`), renders `foot` + titlebars on bare metal |
| `p3-libinput` | `p3-seat-drm`, `p3-gles2-render` | `src/backend/input.blood`, `src/protocols/cursor_shape.blood` | 1,200 | `blood test` + bare-metal keyboard/pointer/VT-switch test |
| `p3-proto-shell-buf` | `p3-gles2-render` | `src/protocols/{layer_shell,xdg_output,xdg_decoration,kde_decoration,dmabuf,viewporter,fractional_scale,single_pixel}.blood` | 1,300 | `blood check` + `waybar`/`wbg`/`foot` fractional-scale smoke test *(sub-caps sum: 1,240)* |
| `p3-proto-output` | `p3-seat-drm`, `p3-gles2-render` | `src/protocols/{output_management,output_power,gamma_control,screencopy,presentation_time}.blood` | 1,160 | `blood test` + `wlr-randr`/`wlopm`/`wlsunset`/`grim` live tests *(sub-caps sum: 1,090)* |
| `p3-proto-desktop` | `p3-libinput`, `p3-gles2-render` | `src/protocols/{session_lock,idle,primary_selection,data_control,activation,pointer_constraints,shortcuts_inhibit}.blood` | 1,260 | `blood test` + `swaylock`/`swayidle`/`wl-copy`/`wl-paste` live tests *(sub-caps sum: 1,250; 40 of session lock's 220 are in `lock_gate.blood`)* |
| `p3-gates-perf` | `p3-proto-shell-buf`, `p3-proto-output`, `p3-proto-desktop` | `scripts/verify-gates.sh` | 210 | All 6 gates in §4 pass (`LOC <= 35k`, `--opt 3`/`s`, RSS/`Private_Dirty`, 0 idle wakeups, `blood profile`, `blood bench`) |
| `p4-xwayland-core` | `p3-gates-perf` | `src/ffi/xcb.blood`, `src/xwayland/{server,shell,xwm}.blood`, `package.blood`, `benches/xwl.blood` | 2,106 + 30 bench | `blood test` (incl. out-of-order `WL_SURFACE_SERIAL` & `WL_SURFACE_ID` unit tests) + `xeyes`/`xterm` launch |
| `p4-xwayland-ipc-clip` | `p4-xwayland-core` | `src/xwayland/{properties,clipboard}.blood` | 800 | `GET_TREE` `window_properties` matches Sway + 242-file i3 X11 test suite smoke run + Gate 1 (`LOC <= 35k`) |
