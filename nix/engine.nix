# Build the public Engine CLI from its pinned source.
{
  pkgs,
  source,
  toolchain,
}:
pkgs.stdenvNoCC.mkDerivation {
  pname = "sangulum-engine";
  version = source.shortRev;
  src = source;
  nativeBuildInputs = toolchain.tools ++ [ pkgs.makeWrapper ];
  env = toolchain.environment // {
    BLOOD_OFFLINE = "1";
  };
  dontConfigure = true;
  buildPhase = ''
    export HOME="$TMPDIR/home"
    mkdir -p "$HOME"
    blood --frozen build -o sangulum-engine
  '';
  installPhase = ''
    install -Dm755 sangulum-engine "$out/bin/sangulum-engine"
    wrapProgram "$out/bin/sangulum-engine" \
      --prefix PATH : "$SANGULUM_BLOOD_V1_PATH" \
      --suffix PATH : ${
        pkgs.lib.makeBinPath [
          pkgs.findutils
          pkgs.git
          pkgs.gnutar
        ]
      } \
      --set BLOOD_CC "$BLOOD_CC" \
      --set SANGULUM_BLOOD_V1_PATH "$SANGULUM_BLOOD_V1_PATH"
  '';
  doInstallCheck = true;
  installCheckPhase = ''
    "$out/bin/sangulum-engine" capabilities --json
  '';
}
