{
  description = "Independent review tools for x86_64 Linux";
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/d5cc6833999746cffdfe0598f7bc801a57b887a9";
    engine = {
      url = "git+https://github.com/timfewi/sangulum.engine.git?ref=main&rev=7214cb32f0c319319dd31c8f5b7d5455c6a6830b";
      flake = false;
    };
  };

  outputs =
    {
      nixpkgs,
      engine,
      ...
    }:
    let
      system = "x86_64-linux";
      pkgs = nixpkgs.legacyPackages.${system};
      toolchain = import ./blood.nix { inherit pkgs; };
      sangulum = import ./engine.nix {
        inherit pkgs toolchain;
        source = engine;
      };
      localTools = [
        pkgs.python3
        pkgs.git
        pkgs.bubblewrap
        sangulum
      ];
      tools = localTools ++ [ pkgs.systemd ];
    in
    {
      packages.${system} = {
        inherit (toolchain) blood;
        local = pkgs.buildEnv {
          name = "verify-review-local";
          paths = localTools;
          pathsToLink = [ "/bin" ];
        };
        default = pkgs.buildEnv {
          name = "verify-review-tools";
          paths = tools;
          pathsToLink = [ "/bin" ];
        };
      };
      devShells.${system}.default = pkgs.mkShellNoCC {
        packages = tools ++ toolchain.tools;
        env = toolchain.environment;
      };
    };
}
