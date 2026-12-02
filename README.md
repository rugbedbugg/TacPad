# TacPad

Zero-dependency Python 3 software NumberPad daemon for ASUS laptops with the **ASUP1411 (`093A:200B`)** I2C HID touchpad.

TacPad reads multitouch frames from `evdev`. Hold the top-right corner icon and lift to toggle NumberPad mode. While active, TacPad grabs the touchpad and emits keys through a `uinput` virtual keyboard (US keymap). It also drives the physical status light through the vendor HID feature report (`0d 14 03 00/01 ad`). Because it runs at the kernel input layer, it works across TTYs, greeters, Wayland compositors and X11.

## Features

- **Pure Python 3 stdlib:** No third-party runtime dependencies.
- **Fail-closed hardware verification:** Checks sysfs device identity, `O_NOFOLLOW`, `flock` exclusion and the cached HID report descriptor SHA-256 before sending any vendor report.
- **Safe state transitions:** Synchronizes on quiet all-fingers-up boundaries. Detects suspend/resume. Always ungrabs the touchpad and turns off the indicator on exit.
- **Least-privilege daemon:** Runs as an unprivileged system user with systemd sandboxing (`DevicePolicy=closed`, no capabilities, no network).

## NixOS Usage (Flake)

Add TacPad to your flake inputs:

```nix
{
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
    tacpad = {
      url = "github:rugbedbugg/TacPad/main";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };
}
```

Import `tacpad.nixosModules.default` and enable it on your laptop host:

```nix
{
  services.tacpad = {
    enable = true;
    indicator = true; # default: true
    hold = 0.7;       # seconds to hold top-right corner before lifting
  };
}
```

The module enables `hardware.uinput`. It installs scoped `udev` rules that trigger `tacpad.service` only when the `ASUP1411` (`093A:200B`) touchpad is present. It runs the daemon under a dedicated locked-down `tacpad` user.

## Non-NixOS Linux Usage

1. Install `tacpad.py`, `tacpad_probe.py`, `tacpad_hid_indicator.py` and `layout.json` to `/usr/local/libexec/tacpad/`. Create a `/usr/local/bin/tacpad` wrapper invoking `python3 /usr/local/libexec/tacpad/tacpad.py "$@"`.
2. Load the `uinput` kernel module and make `/dev/uinput` accessible to the `uinput` group.
3. Create a system user `tacpad` in groups `tacpad`, `input` and `uinput`.
4. Install `contrib/99-tacpad.rules` to `/etc/udev/rules.d/` and `contrib/tacpad.service` to `/etc/systemd/system/`.
5. Reload udev and systemd:
   ```bash
   sudo udevadm control --reload-rules && sudo udevadm trigger
   sudo systemctl daemon-reload
   ```

## CLI and Diagnostics

```bash
# Run in daemon mode (until SIGINT/SIGTERM)
tacpad --indicator

# Run a bounded dry-run test (no grab, no key injection, no hardware writes)
tacpad --dry-run --seconds 30

# Inspect detected ASUP1411 touchpad metadata and HID reports
tacpad-probe inspect

# Observe touch coordinates for calibrating layout.json (read-only)
sudo tacpad-probe monitor --seconds 15

# Inspect the ASUP1411 hidraw interface and report descriptor hash
tacpad-hid-indicator
```

## Testing

```bash
python3 -m unittest discover -v
# or with Nix:
nix flake check
```

## License

MIT. See [LICENSE](LICENSE).
