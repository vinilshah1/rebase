
{
  description = "rebase development environment";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  };

  outputs = { self, nixpkgs }:
    let
      system = "x86_64-linux";
      pkgs = import nixpkgs { inherit system; };
      # Use the upstream security release until the pinned nixpkgs catches up.
      node24 = pkgs.stdenv.mkDerivation rec {
        pname = "nodejs";
        version = "24.24.0";
        src = pkgs.fetchurl {
          url = "https://nodejs.org/dist/v${version}/node-v${version}-linux-x64.tar.xz";
          sha256 = "e18f625c59096773a08eabc889e41a9b44a265478ca3ad36441b66f8216dde17";
        };
        nativeBuildInputs = [ pkgs.patchelf ];
        dontStrip = true;
        dontPatchELF = true;
        installPhase = ''
          mkdir -p "$out"
          cp -r bin include lib share "$out"/
          # Preserve the upstream ELF segment order.
          patchelf --no-sort \
            --set-interpreter "${pkgs.stdenv.cc.bintools.dynamicLinker}" \
            --set-rpath "${pkgs.lib.makeLibraryPath [ pkgs.stdenv.cc.cc.lib pkgs.stdenv.cc.cc.libgcc ]}" \
            "$out/bin/node"
        '';
      };
    in
    {
      devShells.${system}.default = pkgs.mkShell {
        packages = with pkgs; [
          python313
          uv
          ruff
          codex
          opencode
          basedpyright
          openssl
          node24
        ];

        shellHook = ''
          export PYTHONUNBUFFERED=1
          export PYTHONDONTWRITEBYTECODE=1

          echo "Welcome to rebase development"
          echo "Python: $(python --version)"
          echo "Node: $(node --version)"
          echo "uv: $(uv --version)"
        '';
      };
    };
}
