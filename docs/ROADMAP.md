# Bloodward Roadmap & Sway 1.12 Gap Inventory

Exact diff of features and Wayland globals present in pinned Sway 1.12 (`88869399`) that are not yet implemented in Bloodward `1.12.0-beta.1`.

## Desktop Features (Candidates for `1.12.0-beta.2` / `1.12.0`)

1. **Per-window screen sharing (Sway 1.12 headline)**
   - `ext-foreign-toplevel-list-v1` (plus `foreign_toplevel_identifier` in `GET_TREE`)
   - `ext-image-capture-source-v1` (`ext_output_image_capture_source_manager_v1` + `ext_foreign_toplevel_image_capture_source_manager_v1`)
   - `ext-image-copy-capture-v1` (`ext_image_copy_capture_manager_v1`)
   - Includes a `pkg/verify` lockscreen-isolation proof so per-window captures cannot leak while `ext-session-lock-v1` is active.
2. **Zero-copy PipeWire screen capture**
   - `zwlr_export_dmabuf_manager_v1` (dmabuf output export for `xdg-desktop-portal-wlr`, avoiding SHM readback).
3. **Portal modal dialog parenting**
   - `xdg-foreign-v2` (and optionally `v1`) so GTK/Qt file pickers attach cleanly as child dialogs of the requesting window.
4. **Client tearing & surface hint protocols**
   - `wp_tearing_control_manager_v1` (connects client tearing hints to Bloodward's existing `DRM_MODE_PAGE_FLIP_ASYNC` / `allow_tearing` path)
   - `wp_content_type_manager_v1`, `wp_alpha_modifier_v1`, `xdg_toplevel_tag_manager_v1`, `wl_fixes`
5. **IME support (fcitx5 / ibus)**
   - `zwp_text_input_manager_v3` + `zwp_input_method_manager_v2`
6. **Explicit GPU synchronization (NVIDIA / modern Mesa)**
   - `wp_linux_drm_syncobj_manager_v1`
7. **Color management / HDR**
   - `wp_color_manager_v1` (ICC profiles, wide gamut, HDR output)

## Niche / Intentionally Deferred or Omitted

- **Drawing tablets & touchpad gestures:** `zwp_tablet_manager_v2`, `bindgesture` swipe/pinch.
- **VR headsets:** `wp_drm_lease_device_v1`.
- **Flatpak/sandbox global filtering:** `wp_security_context_manager_v1`.
- **Bundled `swaybar` / `swaynag` binaries:** Bloodward parses `bar {}` and serves `GET_BAR_CONFIG` IPC for Waybar/etc., without shipping separate bar/nag binaries.
- **Nested Wayland/X11 host backend:** Bloodward ships bare-metal DRM/KMS + headless backends.
- **Shell-executing `include` (`include $(...)`):** Intentionally disallowed for safety.
