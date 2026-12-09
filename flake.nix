{
  description = "Unofficial client that copies new documents from a bitkasten archive into a folder, with a NixOS module";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";

  outputs =
    { nixpkgs, ... }:
    let
      inherit (nixpkgs) lib;
      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "aarch64-darwin"
      ];
      forSystems = f: lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
      module = ./nix/module.nix;
    in
    {
      nixosModules = {
        default = module;
        bitkasten-fetch = module;
      };

      packages = forSystems (pkgs: rec {
        bitkasten-fetch = pkgs.callPackage ./nix/package.nix { };
        default = bitkasten-fetch;
      });

      checks =
        forSystems (pkgs: {
          # Builds the package, which runs the unit tests.
          bitkasten-fetch = pkgs.callPackage ./nix/package.nix { };
        })
        // {
          x86_64-linux =
            let
              pkgs = nixpkgs.legacyPackages.x86_64-linux;
            in
            {
              bitkasten-fetch = pkgs.callPackage ./nix/package.nix { };
              vm = import ./nix/test.nix { inherit pkgs module; };
            };
        };

      formatter = forSystems (pkgs: pkgs.nixfmt-tree);
    };
}
