# The compiler of the review core and of the pinned Sangulum Engine. Both name it in their package.blood.
{ pkgs }:
let
  version = "0.0.26";
in
rec {
  blood = pkgs.stdenvNoCC.mkDerivation {
    pname = "blood";
    inherit version;
    src = pkgs.fetchurl {
      url = "https://github.com/anomalyco/blood/releases/download/v${version}/blood-${version}-linux-x86_64.tar.gz";
      hash = "sha256-SNhVlUCDERKuNdVpnbmQ7sUXZWbu6OOsKVBf005iweY=";
    };
    nativeBuildInputs = [ pkgs.autoPatchelfHook ];
    buildInputs = [ pkgs.stdenv.cc.cc.lib ];
    dontUnpack = true;
    dontStrip = true;
    dontAutoPatchelf = true;
    installPhase = ''
      mkdir -p "$out/bin" "$out/libexec/blood"
      tar -xzf "$src" -C "$out/libexec/blood"
      autoPatchelf "$out/libexec/blood/blood" "$out/libexec/blood/blood-dev"
      ln -s "$out/libexec/blood/blood" "$out/bin/blood"
    '';
  };
  tools = [
    blood
    pkgs.clang
    pkgs.coreutils
    pkgs.bashInteractive
  ];
  environment = {
    BLOOD_CC = "${pkgs.clang}/bin/clang";
    BLOOD_TOOLCHAIN_AUTO = "0";
    SANGULUM_BLOOD_V1_PATH = pkgs.lib.makeBinPath tools;
  };
}
