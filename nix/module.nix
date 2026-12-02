self:
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.tacpad;
  defaultPackage = self.packages.${pkgs.stdenv.hostPlatform.system}.default;
  layoutFile =
    if cfg.layout == null then
      null
    else
      pkgs.writeText "tacpad-layout.json" (builtins.toJSON cfg.layout);
  args = [
    "--hold"
    (toString cfg.hold)
    (if cfg.indicator then "--indicator" else "--no-indicator")
  ]
  ++ lib.optionals (layoutFile != null) [
    "--layout"
    (toString layoutFile)
  ];
in
{
  options.services.tacpad = {
    enable = lib.mkEnableOption "TacPad software NumberPad daemon for ASUS ASUP1411 touchpads";

    package = lib.mkOption {
      type = lib.types.package;
      default = defaultPackage;
      defaultText = lib.literalExpression "tacpad.packages.\${pkgs.stdenv.hostPlatform.system}.default";
      description = "TacPad package providing the daemon binary.";
    };

    indicator = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Control the physical ASUP1411 status light via its vendor HID feature report.";
    };

    hold = lib.mkOption {
      type = lib.types.numbers.between 0.3 3.0;
      default = 0.7;
      description = "Hold duration in seconds on the top-right corner icon to toggle NumberPad mode.";
    };

    layout = lib.mkOption {
      type = lib.types.nullOr (lib.types.attrsOf lib.types.anything);
      default = null;
      description = "Optional custom layout configuration overriding the bundled layout.json.";
    };
  };

  config = lib.mkIf cfg.enable {
    hardware.uinput.enable = true;

    users.groups.tacpad = { };
    users.users.tacpad = {
      isSystemUser = true;
      group = "tacpad";
      extraGroups = [
        "input"
        "uinput"
      ];
      description = "TacPad ASUP1411 NumberPad daemon";
    };

    services.udev.extraRules = ''
      # Start TacPad automatically when the ASUP1411 (093A:200B) touchpad is present.
      ACTION=="add|change", SUBSYSTEM=="input", KERNEL=="event*", SUBSYSTEMS=="input", ATTRS{id/bustype}=="0018", ATTRS{id/vendor}=="093a", ATTRS{id/product}=="200b", ATTRS{name}=="* Touchpad", TAG+="systemd", ENV{SYSTEMD_WANTS}+="tacpad.service"

      # Grant TacPad access to the ASUP1411 vendor HID interface for indicator control.
      ACTION=="add|change", SUBSYSTEM=="hidraw", KERNEL=="hidraw*", SUBSYSTEMS=="hid", KERNELS=="0018:093A:200B.*", GROUP="tacpad", MODE="0660"
    '';

    systemd.services.tacpad = {
      description = "TacPad ASUP1411 software NumberPad daemon";
      after = [ "systemd-modules-load.service" ];

      serviceConfig = {
        Type = "simple";
        User = "tacpad";
        Group = "tacpad";
        SupplementaryGroups = [
          "input"
          "uinput"
        ];
        ExecStart = "${lib.getExe cfg.package} ${lib.escapeShellArgs args}";
        Restart = "on-failure";
        RestartSec = 1;

        # Hardening
        NoNewPrivileges = true;
        CapabilityBoundingSet = "";
        AmbientCapabilities = "";
        PrivateNetwork = true;
        PrivateTmp = true;
        ProtectSystem = "strict";
        ProtectHome = true;
        ProtectKernelLogs = true;
        ProtectControlGroups = true;
        ProtectClock = true;
        ProtectHostname = true;
        RestrictAddressFamilies = "none";
        RestrictNamespaces = true;
        RestrictRealtime = true;
        RestrictSUIDSGID = true;
        LockPersonality = true;
        MemoryDenyWriteExecute = true;
        SystemCallArchitectures = "native";
        DevicePolicy = "closed";
        DeviceAllow = [
          "/dev/uinput rw"
          "char-input r"
          "char-hidraw rw"
        ];
      };
    };
  };
}
