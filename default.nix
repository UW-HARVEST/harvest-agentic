{ pkgs ? import <nixpkgs> { } }:

let
  llvmPkgs = pkgs.llvmPackages_21;
  libclang = llvmPkgs.libclang.lib;
  clangBin = llvmPkgs.clang-unwrapped;
in
pkgs.rustPlatform.buildRustPackage rec {
  pname = "harvest-code";
  version = "0.1.0";
  cargoLock = {
    lockFile = ./Cargo.lock;
    outputHashes = {
      "harvest-bench-0.1.0" = "sha256-ROVS69ZS70lRppl4dk+dBAr0Ujrv9ulg5ZI2xrGH684=";
    };
  };
  cargoBuildFlags = [ "--bin" "translate" ];

  # The workspace tests drive host tooling the build sandbox does not have -- rustup
  # toolchains, a systemd user manager, a conventional filesystem -- and the inner
  # `cargo check` of the quality measurement reads a target directory that
  # CARGO_BUILD_TARGET, which the check hook sets, moves. They run with `make test`,
  # on a developer host and in CI, not here.
  doCheck = false;
  # cleanSource drops .git and editor droppings, but not gitignored build output.
  # Without this filter every build copies target/ (gigabytes) into the store, and
  # any local `cargo build` changes the source hash and forces a full rebuild.
  src = pkgs.lib.cleanSourceWith {
    src = pkgs.lib.cleanSource ./.;
    filter = path: _type:
      let rel = pkgs.lib.removePrefix (toString ./. + "/") (toString path);
      in rel != "target" && !(pkgs.lib.hasPrefix "benchmark/.tmp" rel);
  };
  nativeBuildInputs = with pkgs; [
    rustPlatform.bindgenHook
    makeWrapper
  ];

  buildInputs = [
    libclang
  ];

  # Required by bindgen during the build phase
  LIBCLANG_PATH = "${libclang}/lib";

  postInstall = ''
    wrapProgram $out/bin/translate \
      --set CLANG_PATH "${clangBin}/bin/clang"
  '';
}

