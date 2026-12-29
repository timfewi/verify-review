{
  description = "Independent review tools for x86_64 Linux";
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/d5cc6833999746cffdfe0598f7bc801a57b887a9";
    engine = {
      url = "git+https://github.com/timfewi/sangulum-engine.git?ref=main&rev=8b62c2d04e2c8c23394c741b7170b4711cfcb4c6";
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
        inherit pkgs;
        # Match package.blood in the locked engine revision.
        toolchain = import ./blood.nix { inherit pkgs; version = "0.0.25"; };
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
