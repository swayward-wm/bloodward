{
  description = "Compact, formally verified, drop-in Sway 1.12 replacement written in Blood";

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

    mkBloodward = pkgs: blood: let
      # Blood 0.0.30 checks Git/tag/workspace receipts as well as package bytes.
      depCache = pkgs.runCommand "bloodward-package-cache" {
        nativeBuildInputs = [blood pkgs.gitMinimal];
        outputHashMode = "recursive";
        outputHash = "sha256-y2BiVOmDQdaVRx35ZakcSOEqkVhMC0OAeafjssmOj7M=";
        GIT_SSL_CAINFO = "${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt";
      } ''
        export HOME="$TMPDIR/home" BLOOD_PKG_CACHE="$TMPDIR/packages"
        mkdir -p "$HOME" "$out" source
        cd source
        cp ${./package.blood} package.blood
        cp ${./package.lock} package.lock
        blood pkg fetch
        # Keep the verified trees and receipts, not the mutable Git mirror.
        cp -R "$BLOOD_PKG_CACHE"/[0-9a-f]* "$BLOOD_PKG_CACHE"/.{git,tag,ws}-* "$out/"
      '';
      deps = runtimeDeps pkgs;
    in pkgs.stdenv.mkDerivation {
      pname = "bloodward";
      version = "1.12.0-beta.1";
      src = pkgs.lib.fileset.toSource {
        root = ./.;
        fileset = pkgs.lib.fileset.unions [./src ./resources ./package.blood ./package.lock];
      };
      nativeBuildInputs = [blood pkgs.clang pkgs.lld pkgs.makeWrapper];
      buildInputs = deps;
      strictDeps = true;
      NIX_CFLAGS_COMPILE = "-isystem ${pkgs.libdrm.dev}/include/libdrm";
      NIX_CFLAGS_LINK = "-Wl,-rpath,${pkgs.lib.makeLibraryPath deps}";
      BLOOD_LIBLLVM = "${pkgs.llvmPackages.libllvm.lib}/lib/libLLVM.so";
      buildPhase = ''
        runHook preBuild
        export HOME="$TMPDIR/home" BLOOD_PKG_CACHE="$TMPDIR/packages"
        mkdir -p "$HOME" "$BLOOD_PKG_CACHE"
        cp -R ${depCache}/. "$BLOOD_PKG_CACHE/"
        BLOOD_CPU=generic blood build bloodward.main --offline --release --opt 3 --lto thin -o bloodward
        runHook postBuild
      '';
      installPhase = ''
        runHook preInstall
        install -Dm755 bloodward "$out/bin/bloodward"
        wrapProgram "$out/bin/bloodward" --inherit-argv0 --prefix PATH : ${pkgs.lib.makeBinPath [pkgs.xwayland]}
        ln -s bloodward "$out/bin/bloodwardmsg"
        install -m755 resources/bloodward-session "$out/bin/bloodward-session"
        install -Dm644 resources/bloodward.desktop "$out/share/wayland-sessions/bloodward.desktop"
        install -Dm644 resources/bloodward.service "$out/lib/systemd/user/bloodward.service"
        install -m644 resources/bloodward-shutdown.target "$out/lib/systemd/user/"
        install -Dm644 resources/bloodward-portals.conf "$out/share/xdg-desktop-portal/bloodward-portals.conf"
        substituteInPlace "$out/share/wayland-sessions/bloodward.desktop" "$out/lib/systemd/user/bloodward.service" \
          --replace-fail '=bloodward-session' "=$out/bin/bloodward-session"
        runHook postInstall
      '';
      doInstallCheck = true;
      installCheckPhase = ''
        runHook preInstallCheck
        WLR_BACKENDS=headless "$out/bin/bloodward" --version | grep '^bloodward version '
        WLR_BACKENDS=headless "$out/bin/bloodwardmsg" --version | grep '^bloodwardmsg version '
        runHook postInstallCheck
      '';
      passthru.providedSessions = ["bloodward"];
      meta = {
        description = "Compact, formally verified, drop-in Sway 1.12 replacement written in Blood";
        homepage = "https://github.com/swayward-wm/bloodward";
        license = pkgs.lib.licenses.gpl3Plus;
        mainProgram = "bloodward";
        platforms = systems;
      };
    };

    mkAsSway = pkgs: bloodward: pkgs.symlinkJoin {
      name = "bloodward-as-sway-${bloodward.version}";
      paths = [bloodward];
      postBuild = ''
        ln -s bloodward "$out/bin/sway"
        ln -s bloodwardmsg "$out/bin/swaymsg"
        substitute "${bloodward}/share/wayland-sessions/bloodward.desktop" "$out/share/wayland-sessions/sway.desktop" \
          --replace-fail 'Name=Bloodward' 'Name=Sway (Bloodward)'
      '';
      passthru.providedSessions = ["bloodward" "sway"];
      meta = bloodward.meta // {mainProgram = "sway";};
    };
  in {
    packages = forAllSystems (system: pkgs: let
      blood = mkBlood system pkgs;
      bloodward = mkBloodward pkgs blood;
    in {
      inherit blood bloodward;
      bloodward-as-sway = mkAsSway pkgs bloodward;
      default = bloodward;
    });

    overlays.default = final: _: {
      bloodward = mkBloodward final (mkBlood final.stdenv.hostPlatform.system final);
      bloodward-as-sway = mkAsSway final final.bloodward;
    };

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
