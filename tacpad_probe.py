#!/usr/bin/env python3
"""Inspect the ASUP1411 touchpad without changing its mode."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import select
import stat
import struct
import sys
import time


SYS_INPUT = Path("/sys/class/input")
HID_PARENT = re.compile(r"0018:093A:200B\.[0-9A-Fa-f]+")
INPUT_EVENT = struct.Struct("@llHHi")
ABS_INFO = struct.Struct("=iiiiii")
INPUT_ID = struct.Struct("=HHHH")
EXPECTED_ID = (0x18, 0x093A, 0x200B)
ABS_MT_SLOT = 0x2F
ABS_MT_POSITION_X = 0x35
ABS_MT_POSITION_Y = 0x36
ABS_MT_TRACKING_ID = 0x39


def report_sizes(descriptor):
    """Count report bits from the cached HID descriptor."""
    sizes = {"input": {}, "output": {}, "feature": {}}
    state = {"size": 0, "count": 0, "id": 0}
    stack = []
    offset = 0
    while offset < len(descriptor):
        prefix = descriptor[offset]
        offset += 1
        if prefix == 0xFE:
            if offset + 2 > len(descriptor):
                raise ValueError("Truncated HID long item")
            length = descriptor[offset]
            offset += 2
            if offset + length > len(descriptor):
                raise ValueError("Truncated HID long item payload")
            offset += length
            continue
        length = (0, 1, 2, 4)[prefix & 3]
        if offset + length > len(descriptor):
            raise ValueError("Truncated HID short item")
        value = int.from_bytes(descriptor[offset : offset + length], "little")
        offset += length
        item_type = (prefix >> 2) & 3
        tag = prefix >> 4
        if item_type == 1:
            if tag in (7, 8, 9):
                state[{7: "size", 8: "id", 9: "count"}[tag]] = value
            elif tag == 10:
                stack.append(state.copy())
            elif tag == 11:
                if not stack:
                    raise ValueError("Unmatched HID global pop")
                state = stack.pop()
        elif item_type == 0 and tag in (8, 9, 11):
            kind = {8: "input", 9: "output", 11: "feature"}[tag]
            report = state["id"]
            sizes[kind][report] = (
                sizes[kind].get(report, 0) + state["size"] * state["count"]
            )
    return {
        kind: {
            f"0x{report:02x}": {
                "payload_bits": bits,
                "total_bytes": (bits + 7) // 8 + bool(report),
            }
            for report, bits in sorted(reports.items())
        }
        for kind, reports in sizes.items()
    }


def discover():
    devices = []
    for event in sorted(SYS_INPUT.glob("event*")):
        device = (event / "device").resolve()
        hid = next(
            (parent for parent in device.parents if HID_PARENT.fullmatch(parent.name)),
            None,
        )
        if hid is None:
            continue
        name = (device / "name").read_text().strip()
        if not name.endswith(" Touchpad"):
            continue
        devices.append(
            {
                "event": str(Path("/dev/input") / event.name),
                "name": name,
                "sysfs": str(device),
                "hid_parent": str(hid),
                "device_number": (event / "dev").read_text().strip(),
                "id": {
                    field: (device / "id" / field).read_text().strip()
                    for field in ("bustype", "vendor", "product", "version")
                },
                "reports": report_sizes((hid / "report_descriptor").read_bytes()),
            }
        )
    return devices


def evdev_read(fd, number, length):
    request = (2 << 30) | (length << 16) | (ord("E") << 8) | number
    buffer = bytearray(length)
    fcntl.ioctl(fd, request, buffer)
    return buffer


def axis_info(fd, code):
    values = ABS_INFO.unpack(evdev_read(fd, 0x40 + code, ABS_INFO.size))
    return dict(zip(("value", "min", "max", "fuzz", "flat", "resolution"), values))


def has_bit(bits, code):
    return code // 8 < len(bits) and bool(bits[code // 8] & (1 << (code % 8)))


def validate_fd(fd, device):
    info = os.fstat(fd)
    if not stat.S_ISCHR(info.st_mode):
        raise ValueError("Refuse a non-character input device")
    number = f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}"
    if number != device["device_number"]:
        raise ValueError("Input device changed while opening it")
    resolved = (Path("/sys/dev/char") / number / "device").resolve()
    if resolved != Path(device["sysfs"]):
        raise ValueError("Opened device does not match the validated HID parent")
    identity = INPUT_ID.unpack(evdev_read(fd, 0x02, INPUT_ID.size))
    if identity[:3] != EXPECTED_ID:
        raise ValueError("Opened device does not match ASUP1411 093A:200B")
    name = evdev_read(fd, 0x06, 256).split(b"\0", 1)[0].decode()
    if name != device["name"]:
        raise ValueError("Opened device has an unexpected input name")
    events = evdev_read(fd, 0x20, 8)
    axes = evdev_read(fd, 0x23, 8)
    keys = evdev_read(fd, 0x21, 96)
    if not all(has_bit(events, code) for code in (0, 1, 3)):
        raise ValueError("Touchpad lacks required event types")
    required_axes = (
        ABS_MT_SLOT,
        ABS_MT_POSITION_X,
        ABS_MT_POSITION_Y,
        ABS_MT_TRACKING_ID,
    )
    if not all(has_bit(axes, code) for code in required_axes):
        raise ValueError("Touchpad lacks slot-based multitouch axes")
    if not has_bit(keys, 0x14A):
        raise ValueError("Touchpad lacks BTN_TOUCH")
    result = {code: axis_info(fd, code) for code in required_axes}
    if result[ABS_MT_SLOT]["min"] != 0:
        raise ValueError("Unsupported nonzero first multitouch slot")
    if not 1 <= result[ABS_MT_SLOT]["max"] + 1 <= 64:
        raise ValueError("Unsupported multitouch slot count")
    for code in (ABS_MT_POSITION_X, ABS_MT_POSITION_Y):
        if result[code]["max"] <= result[code]["min"]:
            raise ValueError("Invalid touchpad coordinate range")
    return result


def slot_values(fd, code, count):
    length = (count + 1) * 4
    request = (2 << 30) | (length << 16) | (ord("E") << 8) | 0x0A
    buffer = bytearray(struct.pack("=i", code) + bytes(count * 4))
    fcntl.ioctl(fd, request, buffer)
    return struct.unpack(f"={count + 1}i", buffer)[1:]


class TouchFrames:
    def __init__(self, slot_count, current_slot=0):
        self.slot = current_slot
        self.slots = [
            {"tracking_id": -1, "x": None, "y": None} for _ in range(slot_count)
        ]
        self.clicked = False
        self.cancelled = False
        self.samples = []
        self.seen_ids = set()

    def sample(self):
        contact = self.slots[self.slot]
        if contact["tracking_id"] < 0:
            return
        self.seen_ids.add(contact["tracking_id"])
        if len(self.seen_ids) > 1:
            self.cancelled = True
        if contact["x"] is not None and contact["y"] is not None:
            self.samples.append(contact.copy())
        if len(self.samples) > 256:
            raise ValueError("Too many position updates in one touch frame")

    def feed(self, event_type, code, value):
        if event_type == 0 and code == 3:
            raise ValueError("SYN_DROPPED: stop and rerun the read-only monitor")
        if event_type == 3:
            if code == ABS_MT_SLOT:
                if not 0 <= value < len(self.slots):
                    raise ValueError("Touchpad reported an invalid slot")
                self.slot = value
            elif code in (ABS_MT_TRACKING_ID, ABS_MT_POSITION_X, ABS_MT_POSITION_Y):
                if code == ABS_MT_TRACKING_ID:
                    self.sample()
                field = {
                    ABS_MT_TRACKING_ID: "tracking_id",
                    ABS_MT_POSITION_X: "x",
                    ABS_MT_POSITION_Y: "y",
                }[code]
                self.slots[self.slot][field] = value
                if code != ABS_MT_TRACKING_ID or value >= 0:
                    self.sample()
                if sum(slot["tracking_id"] >= 0 for slot in self.slots) > 1:
                    self.cancelled = True
        elif event_type == 1 and code == 0x110:
            self.clicked = bool(value)
            self.cancelled |= self.clicked
        if event_type == 0 and code == 0:
            frame = {
                "contacts": [
                    dict(slot=index, **contact)
                    for index, contact in enumerate(self.slots)
                    if contact["tracking_id"] >= 0
                ],
                "physical_click": self.clicked,
                "cancelled": self.cancelled,
                "samples": self.samples,
            }
            self.cancelled = False
            self.samples = []
            self.seen_ids = {
                slot["tracking_id"] for slot in self.slots if slot["tracking_id"] >= 0
            }
            return frame
        return None


def monitor(device, seconds):
    fd = os.open(device["event"], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        axes = validate_fd(fd, device)
        print(json.dumps({"axes": axes}), flush=True)
        count = axes[ABS_MT_SLOT]["max"] + 1
        frames = TouchFrames(count, axes[ABS_MT_SLOT]["value"])
        for code, field in (
            (ABS_MT_TRACKING_ID, "tracking_id"),
            (ABS_MT_POSITION_X, "x"),
            (ABS_MT_POSITION_Y, "y"),
        ):
            for slot, value in zip(frames.slots, slot_values(fd, code, count)):
                slot[field] = value
        frames.clicked = has_bit(evdev_read(fd, 0x18, 96), 0x110)
        print(
            f"Observe {device['name']} for {seconds:g}s. "
            "No grab, key injection or hardware writes.",
            flush=True,
        )
        start = time.monotonic()
        deadline = start + seconds
        pending = b""
        previous = None
        last_print = start - 1
        while time.monotonic() < deadline:
            ready, _, _ = select.select([fd], [], [], max(0, deadline - time.monotonic()))
            if not ready:
                break
            chunk = os.read(fd, INPUT_EVENT.size * 64)
            if not chunk:
                raise OSError("Touchpad disconnected")
            pending += chunk
            while len(pending) >= INPUT_EVENT.size:
                _, _, event_type, code, value = INPUT_EVENT.unpack_from(pending)
                pending = pending[INPUT_EVENT.size :]
                frame = frames.feed(event_type, code, value)
                if frame is None:
                    continue
                now = time.monotonic()
                boundary = previous is None or (
                    [c["tracking_id"] for c in frame["contacts"]]
                    != [c["tracking_id"] for c in previous["contacts"]]
                    or frame["physical_click"] != previous["physical_click"]
                )
                if boundary or (frame != previous and now - last_print >= 0.1):
                    print(json.dumps({"seconds": round(now - start, 3), **frame}), flush=True)
                    last_print = now
                previous = frame
        print("Monitor finished. No device state was changed.", flush=True)
    finally:
        os.close(fd)


def duration(value):
    seconds = float(value)
    if not 1 <= seconds <= 60:
        raise argparse.ArgumentTypeError("Use a duration between 1 and 60 seconds")
    return seconds


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("inspect", help="Read cached sysfs metadata only")
    observe = commands.add_parser("monitor", help="Read only this touchpad's evdev node")
    observe.add_argument("--seconds", type=duration, required=True)
    args = parser.parse_args()
    try:
        devices = discover()
        if not devices:
            raise ValueError("No ASUP1411 093A:200B touchpad found")
        if args.command in (None, "inspect"):
            print(json.dumps(devices, indent=2))
        else:
            if len(devices) != 1:
                raise ValueError("Refuse to select between multiple matching touchpads")
            monitor(devices[0], args.seconds)
    except PermissionError:
        parser.exit(1, "Permission denied. Run the bounded monitor with sudo in your terminal.\n")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
