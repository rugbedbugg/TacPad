#!/usr/bin/env python3
"""Inspect or explicitly test the ASUP1411 vendor indicator report."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import stat
import struct
import sys
import time

import tacpad_probe as probe


SYS_HIDRAW = Path("/sys/class/hidraw")
DESCRIPTOR_SHA256 = "54f84ba49e890c0d180a8bf64774d633631ad456044390ca23e575739ffc2bb7"
HIDIOCGRAWINFO = 0x80084803
HIDIOCGRDESCSIZE = 0x80044801
HIDIOCGRDESC = 0x90044802
HIDIOCSFEATURE = 0xC0054806
# Match the indicator feature report in AsusNUMPADFilter 17.0.0.16.
PACKETS = {False: bytes.fromhex("0d 14 03 00 ad"), True: bytes.fromhex("0d 14 03 01 ad")}


def discover(device):
    matches = []
    parent = Path(device["hid_parent"])
    for candidate in SYS_HIDRAW.glob("hidraw*"):
        if (candidate / "device").resolve() == parent:
            descriptor = (parent / "report_descriptor").read_bytes()
            matches.append(
                {
                    "path": str(Path("/dev") / candidate.name),
                    "parent": str(parent),
                    "device_number": (candidate / "dev").read_text().strip(),
                    "descriptor_sha256": hashlib.sha256(descriptor).hexdigest(),
                }
            )
    if len(matches) != 1:
        raise ValueError("Expect exactly one hidraw interface on the ASUP1411")
    return matches[0]


def query(fd, request, length, initial=b""):
    buffer = bytearray(length)
    buffer[:len(initial)] = initial
    fcntl.ioctl(fd, request, buffer)
    return buffer


def validate(fd, device):
    info = os.fstat(fd)
    number = f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}"
    if not stat.S_ISCHR(info.st_mode) or number != device["device_number"]:
        raise ValueError("Opened hidraw device changed or is not a character device")
    if (Path("/sys/dev/char") / number / "device").resolve() != Path(device["parent"]):
        raise ValueError("Opened hidraw interface has the wrong HID parent")
    identity = struct.unpack("=IHH", query(fd, HIDIOCGRAWINFO, 8))
    if identity != probe.EXPECTED_ID:
        raise ValueError("Opened hidraw interface is not ASUP1411 093A:200B")
    length = struct.unpack("=I", query(fd, HIDIOCGRDESCSIZE, 4))[0]
    if not 1 <= length <= 4096:
        raise ValueError("Invalid cached HID descriptor size")
    descriptor = query(fd, HIDIOCGRDESC, 4100, struct.pack("=I", length))
    digest = hashlib.sha256(descriptor[4:4 + length]).hexdigest()
    if digest != DESCRIPTOR_SHA256 or device["descriptor_sha256"] != digest:
        raise ValueError("HID descriptor changed. Review it before sending vendor reports")


class HIDIndicator:
    def __init__(self, touchpad):
        self.fd = None
        self.may_be_on = False
        self.off_attempted = False
        device = discover(touchpad)
        try:
            self.fd = os.open(device["path"], os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
            validate(self.fd, device)
        except BaseException:
            self.close()
            raise

    def send(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("Only fixed ON and OFF indicator reports are permitted")
        packet = bytearray(PACKETS[enabled])
        if fcntl.ioctl(self.fd, HIDIOCSFEATURE, packet) != len(packet):
            raise OSError("Kernel did not accept the full indicator feature report")

    def set(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("Only a boolean indicator state is permitted")
        if enabled:
            self.may_be_on = True
            self.off_attempted = False
        else:
            self.off_attempted = True
        self.send(enabled)
        self.may_be_on = enabled

    def close(self):
        if self.fd is None:
            return
        try:
            if self.may_be_on and not self.off_attempted:
                self.off_attempted = True
                self.send(False)
        finally:
            try:
                os.close(self.fd)
            finally:
                self.fd = None
                self.may_be_on = False
                self.off_attempted = False


def test_indicator(touchpad, seconds, off_only=False):
    fd = os.open(touchpad["event"], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    indicator = None
    off_sent = False
    try:
        probe.validate_fd(fd, touchpad)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise OSError("Stop the NumberPad driver before a vendor indicator test") from None
        indicator = HIDIndicator(touchpad)
        if off_only:
            try:
                indicator.set(False)
                off_sent = True
            except BaseException as exc:
                print(f"Candidate OFF request failed: {exc}", file=sys.stderr, flush=True)
                raise
        else:
            print(
                "Experimental vendor ON request. Keep hands off and watch the indicator.",
                flush=True,
            )
            try:
                indicator.set(True)
            except BaseException as exc:
                print(
                    f"ON request failed: {exc}. Attempting candidate OFF.",
                    file=sys.stderr,
                    flush=True,
                )
                raise
            print(f"ON report accepted. Attempt OFF after {seconds:g} seconds.", flush=True)
            time.sleep(seconds)
    finally:
        try:
            if indicator is not None:
                off_attempted = indicator.may_be_on
                try:
                    indicator.close()
                except BaseException as exc:
                    print(
                        f"WARNING: candidate OFF or cleanup failed: {exc}. Device state is uncertain.",
                        file=sys.stderr,
                        flush=True,
                    )
                    raise
                if off_attempted or off_sent:
                    print("Candidate OFF accepted. Verify the physical light and pointer.", flush=True)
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
    commands = parser.add_mutually_exclusive_group()
    commands.add_argument("--pulse", action="store_true")
    commands.add_argument("--off", action="store_true")
    parser.add_argument("--allow-vendor-write", action="store_true")
    parser.add_argument("--seconds", type=duration, default=3)
    args = parser.parse_args()
    if (args.pulse or args.off) and not args.allow_vendor_write:
        parser.error("Vendor tests require explicit --allow-vendor-write")
    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        devices = probe.discover()
        if len(devices) != 1:
            raise ValueError("Expect exactly one ASUP1411 touchpad")
        if args.pulse or args.off:
            test_indicator(devices[0], args.seconds, args.off)
        else:
            print(json.dumps(discover(devices[0]), indent=2))
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Vendor indicator test failed: {exc}\n")
    finally:
        signal.signal(signal.SIGTERM, previous)
    return 0


if __name__ == "__main__":
    sys.exit(main())
