#!/usr/bin/env python3
"""Inspect or briefly test only the ASUP1411's standard NumLock LED."""

import argparse
from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import stat
import sys
import time

import tacpad_probe as probe


SYS_LEDS = Path("/sys/class/leds")


def discover_led(device):
    matches = []
    hid_parent = Path(device["hid_parent"])
    for candidate in SYS_LEDS.glob("*::numlock"):
        led = candidate.resolve(strict=True)
        if hid_parent not in led.parents:
            continue
        parent = led.parent
        if not (parent / "name").read_text().strip().endswith(" Keyboard"):
            continue
        identity = tuple(
            int((parent / "id" / field).read_text().strip(), 16)
            for field in ("bustype", "vendor", "product")
        )
        if identity == probe.EXPECTED_ID:
            matches.append(led)
    if len(matches) != 1:
        raise ValueError("Expect exactly one NumLock LED on the ASUP1411")
    return matches[0]


def parse_state(brightness, maximum, trigger_text):
    brightness = int(brightness.strip())
    maximum = int(maximum.strip())
    active = re.findall(r"\[([^\]]+)\]", trigger_text)
    if maximum != 1 or brightness not in (0, 1) or len(active) != 1:
        raise ValueError("Unexpected NumLock LED state")
    return {"brightness": brightness, "trigger": active[0]}


def read_state(path):
    return parse_state(
        *((path / attribute).read_text() for attribute in ("brightness", "max_brightness", "trigger"))
    )


class StatusLED:
    def __init__(self, path):
        self.path = path
        self.original = None
        self.dirty = False
        self.fds = {}
        self.resources = ExitStack()
        try:
            directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            self.resources.callback(os.close, directory)
            parent_info = os.fstat(directory)
            if (
                Path(f"/proc/self/fd/{directory}").resolve() != path
                or not path.is_relative_to("/sys/devices")
                or parent_info.st_dev != Path("/sys").stat().st_dev
                or not stat.S_ISDIR(parent_info.st_mode)
            ):
                raise ValueError("Opened LED directory is not the expected sysfs device")
            for attribute in ("brightness", "trigger", "max_brightness"):
                target = path / attribute
                mode = os.O_RDONLY if attribute == "max_brightness" else os.O_RDWR
                fd = os.open(attribute, mode | os.O_NOFOLLOW, dir_fd=directory)
                self.resources.callback(os.close, fd)
                self.fds[attribute] = fd
                info = os.fstat(fd)
                if (
                    Path(f"/proc/self/fd/{fd}").resolve() != target
                    or not stat.S_ISREG(info.st_mode)
                    or info.st_dev != parent_info.st_dev
                    or info.st_uid != 0
                ):
                    raise ValueError("LED attribute changed while opening it")
            self.original = self.state()
            if self.original["trigger"] not in ("none", "kbd-numlock"):
                raise ValueError("Refuse to replace a custom LED trigger")
        except BaseException:
            self.close()
            raise

    def state(self):
        values = []
        for attribute in ("brightness", "max_brightness", "trigger"):
            fd = self.fds[attribute]
            os.lseek(fd, 0, os.SEEK_SET)
            data = os.read(fd, 4096)
            if len(data) == 4096:
                raise ValueError("LED attribute exceeds the supported length")
            values.append(data.decode("ascii"))
        return parse_state(*values)

    def write(self, attribute, value):
        fd = self.fds[attribute]
        data = f"{value}\n".encode()
        os.lseek(fd, 0, os.SEEK_SET)
        if os.write(fd, data) != len(data):
            raise OSError(f"Short write to the LED {attribute}")

    def set(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("Use only a boolean LED state")
        self.dirty = True
        self.write("trigger", "none")
        self.write("brightness", int(enabled))

    def close(self):
        errors = []
        final = self.original
        try:
            if self.dirty:
                for attribute in ("brightness", "trigger"):
                    try:
                        self.write(attribute, self.original[attribute])
                    except BaseException as exc:
                        errors.append(exc)
                try:
                    final = self.state()
                    if final["trigger"] != self.original["trigger"]:
                        raise OSError("LED trigger did not return to its saved value")
                    if final["trigger"] == "none" and final != self.original:
                        raise OSError("Manual LED brightness did not return to its saved value")
                except BaseException as exc:
                    errors.append(exc)
                self.dirty = False
        finally:
            try:
                self.resources.close()
            finally:
                self.fds.clear()
        if errors:
            raise errors[0]
        return final


def pulse(device, path, seconds):
    fd = os.open(device["event"], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    led = None
    try:
        probe.validate_fd(fd, device)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise OSError("Stop the running NumberPad driver before testing its LED") from None
        led = StatusLED(path)
        print(f"Saved LED state: {led.original}", flush=True)
        print(f"Request indicator ON for {seconds:g} seconds. Watch the small light.", flush=True)
        led.set(True)
        print(f"Kernel LED state: {led.state()}", flush=True)
        time.sleep(seconds)
    finally:
        try:
            if led is not None:
                try:
                    final = led.close()
                except BaseException:
                    print("WARNING: LED restoration failed. Its state may still be changed.", file=sys.stderr, flush=True)
                    raise
                print(f"Restored the LED trigger. Final state: {final}", flush=True)
        finally:
            os.close(fd)


def duration(value):
    seconds = float(value)
    if not 1 <= seconds <= 5:
        raise argparse.ArgumentTypeError("Use a duration from 1 to 5 seconds")
    return seconds


def interrupted(signum, frame):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pulse", action="store_true", help="Explicitly test a brief LED pulse")
    parser.add_argument("--seconds", type=duration, default=3)
    args = parser.parse_args()
    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        devices = probe.discover()
        if len(devices) != 1:
            raise ValueError("Expect exactly one ASUP1411 touchpad")
        path = discover_led(devices[0])
        if args.pulse:
            pulse(devices[0], path, args.seconds)
        else:
            print(json.dumps({"led": str(path), **read_state(path)}, indent=2))
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError) as exc:
        parser.exit(1, f"LED test failed: {exc}\n")
    finally:
        signal.signal(signal.SIGTERM, previous)
    return 0


if __name__ == "__main__":
    sys.exit(main())
