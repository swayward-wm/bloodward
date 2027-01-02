# Vendored Wayland protocol descriptions

Phase 3 XMLs are from wayland-protocols 1.50 (the version pinned by
`flake.lock`) and wlroots commit `9c05a3a16c4d7fcd96845a0d396320e13e1f2c77`
(the `wlr-*` files and `server-decoration.xml`). They retain their upstream
copyright and license notices. The core and xdg-shell XMLs still come from
Nix. Regenerate bindings with `nix develop -c tools/wlgen/generate.sh`.

`tablet-v2.xml` is included only to resolve cursor-shape's tablet-tool
object type; there is no tablet global. Registering a protocol's wire
types doesn't advertise it. The implementation chooses the Sway-compatible
advertised version independently of the version in the XML (e.g. DMA-BUF v5).
