{
  description = "TacPad: software NumberPad daemon for ASUS ASUP1411 (093A:200B) touchpads";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
  };

  outputs =
    { self, nixpkgs }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
      ];
      forAllSystems =
        f:
        nixpkgs.lib.genAttrs systems (
          system:
          f {
            inherit system;
            pkgs = import nixpkgs { inherit system; };
          }
        );
    in
    {
      packages = forAllSystems (
        { pkgs, ... }:
        let
          tacpad = pkgs.callPackage ./nix/package.nix { };
        in
        {
          default = tacpad;
          inherit tacpad;
        }
      );

      checks = forAllSystems (
        { system, ... }:
        {
          package = self.packages.${system}.default;
        }
      );

      formatter = forAllSystems ({ pkgs, ... }: pkgs.nixfmt);

      nixosModules = {
        default = import ./nix/module.nix self;
        tacpad = self.nixosModules.default;
      };
    };
}
