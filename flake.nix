{
  description = "bloodward - the suckless, Sway-compatible Wayland compositor written in Blood";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  };

  outputs = {
    self,
    nixpkgs,
  }: let
    bloodVersion = "0.0.30";
    bloodSources = {
      x86_64-linux = {
        arch = "linux-x86_64";
        sha256 = "634709a5df3dcea0b6922ad6d48c426cfe92987f1457c4a13e678ab4915cf1ab";
      };
      aarch64-linux = {
        arch = "linux-arm64";
        sha256 = "db755c912a1de54152ba1cb7bebcc0cf7266356416df4f29e650df3bae96a387";
      };
    };

    systems = builtins.attrNames bloodSources;
    forAllSystems = fn:
      nixpkgs.lib.genAttrs systems (system: fn system nixpkgs.legacyPackages.${system});

    mkBlood = system: pkgs: let
      srcInfo = bloodSources.${system};
    in
      pkgs.stdenv.mkDerivation {
        pname = "blood";
        version = bloodVersion;

        src = pkgs.fetchurl {
          url = "https://github.com/anomalyco/blood/releases/download/v${bloodVersion}/blood-${bloodVersion}-${srcInfo.arch}.tar.gz";
          inherit (srcInfo) sha256;
        };

        nativeBuildInputs = [pkgs.autoPatchelfHook];
        buildInputs = [
          pkgs.stdenv.cc.cc.lib
          pkgs.zlib
        ];

        dontConfigure = true;
        dontBuild = true;
        sourceRoot = ".";

        installPhase = ''
          runHook preInstall
          mkdir -p $out/bin $out/lib/blood
          if [ -f blood ]; then
            cp -r ./* $out/lib/blood/
          else
            cp -r ./*/* $out/lib/blood/
          fi
          if [ -f $out/lib/blood/bin/blood ]; then
            ln -s $out/lib/blood/bin/blood $out/bin/blood
          elif [ -f $out/lib/blood/blood ]; then
            ln -s $out/lib/blood/blood $out/bin/blood
          fi
          runHook postInstall
        '';
      };

    runtimeDeps = pkgs:
      with pkgs; [
        wayland
        libxkbcommon
        libdrm
        libgbm
        libGL
        libinput
        udev
        seatd
        libdisplay-info
        libxcb # Includes libxcb-xfixes and libxcb-res.
        xcbutilwm
        xcbutilerrors
        xcbutilrenderutil
        libxcursor
        cairo
        pango
        glib
        fontconfig
      ];
  in {
    packages = forAllSystems (system: pkgs: {
      blood = mkBlood system pkgs;
    });

    devShells = forAllSystems (system: pkgs: let
      blood = mkBlood system pkgs;
    in {
      default = pkgs.mkShell {
        nativeBuildInputs =
          [blood]
          ++ (with pkgs; [
            clang
            lld
            pkg-config
            wayland-scanner
            wl-clipboard
            swaylock
            python3
            foot
            gdb
            strace
          ]);

        buildInputs =
          (runtimeDeps pkgs)
          ++ (with pkgs; [
            wayland-protocols
            xwayland
            freetype
          ]);

        # xf86drm.h includes <drm.h> from libdrm's nested UAPI include directory.
        NIX_CFLAGS_COMPILE = "-isystem ${pkgs.libdrm.dev}/include/libdrm";
        NIX_CFLAGS_LINK = "-Wl,-rpath,${pkgs.lib.makeLibraryPath (runtimeDeps pkgs)}";
        BLOOD_LIBLLVM = "${pkgs.llvmPackages.libllvm.lib}/lib/libLLVM.so";

        shellHook = ''
          echo "bloodward dev shell ($(blood --version 2>/dev/null || echo 'blood'))"
        '';
      };
    });
  };
}
