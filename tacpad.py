#!/usr/bin/env python3
"""TacPad: software NumberPad daemon for the ASUP1411 touchpad (US keymap)."""

import argparse
from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path
import select
import signal
import stat
import struct
import sys
import time

import tacpad_hid_indicator as hid_indicator
import tacpad_probe as probe


EVIOCGRAB = 0x40044590
EVIOCSCLOCKID = 0x400445A0
UI_DEV_CREATE = 0x5501
UI_DEV_DESTROY = 0x5502
UI_DEV_SETUP = 0x405C5503
UI_SET_EVBIT = 0x40045564
UI_SET_KEYBIT = 0x40045565
KEYS = {
    **{str(number): (number + 1,) for number in range(1, 10)},
    "0": (11,),
    "-": (12,),
    "=": (13,),
    "Backspace": (14,),
    "Enter": (28,),
    ".": (52,),
    "/": (53,),
    "*": (42, 9),
    "%": (42, 6),
    "+": (42, 13),
}


class Layout:
    def __init__(self, config):
        self.x_min, self.x_max = config["x_range"]
        self.y_min, self.y_max = config["y_range"]
        margins = config["margins"]
        self.left = self.x_min + margins["left"]
        self.right = self.x_max - margins["right"]
        self.top = self.y_min + margins["top"]
        self.bottom = self.y_max - margins["bottom"]
        self.icon_left = self.x_max - config["toggle"]["width"]
        self.icon_bottom = self.y_min + config["toggle"]["height"]
        self.keys = config["keys"]
        if not self.x_min <= self.left < self.right <= self.x_max:
            raise ValueError("Invalid horizontal grid margins")
        if not self.y_min <= self.top < self.bottom <= self.y_max:
            raise ValueError("Invalid vertical grid margins")
        if not self.x_min < self.icon_left < self.x_max:
            raise ValueError("Invalid toggle width")
        if not self.y_min < self.icon_bottom < self.y_max:
            raise ValueError("Invalid toggle height")
        if len(self.keys) != 4 or any(len(row) != 5 for row in self.keys):
            raise ValueError("Expect a four-row, five-column layout")
        if any(key not in KEYS for row in self.keys for key in row):
            raise ValueError("Unsupported layout key")

    def validate_axes(self, axes):
        for code, expected in (
            (probe.ABS_MT_POSITION_X, (self.x_min, self.x_max)),
            (probe.ABS_MT_POSITION_Y, (self.y_min, self.y_max)),
        ):
            if (axes[code]["min"], axes[code]["max"]) != expected:
                raise ValueError("Touchpad ranges changed. Recalibrate the layout first")

    def is_toggle(self, x, y):
        return (
            self.icon_left <= x <= self.x_max
            and self.y_min <= y <= self.icon_bottom
        )

    def key_at(self, x, y):
        if self.is_toggle(x, y):
            return None
        if not self.left <= x < self.right or not self.top <= y < self.bottom:
            return None
        column = int((x - self.left) * 5 / (self.right - self.left))
        row = int((y - self.top) * 4 / (self.bottom - self.top))
        return self.keys[row][column]


@dataclass
class Gesture:
    tracking_id: int
    x: int
    y: int
    started: float
    corner: bool
    key: str | None
    valid: bool = True
    armed: bool = False


class TouchEngine:
    def __init__(self, layout, hold=0.7, movement=90, tap_limit=0.5):
        self.layout = layout
        self.hold = hold
        self.movement = movement
        self.tap_limit = tap_limit
        self.enabled = False
        self.blocked = True
        self.gesture = None

    def reset(self, enabled):
        self.enabled = enabled
        self.blocked = False
        self.gesture = None

    def tick(self, now):
        gesture = self.gesture
        if gesture and gesture.valid and gesture.corner:
            gesture.armed = now - gesture.started >= self.hold

    def next_timer(self):
        gesture = self.gesture
        if gesture and gesture.valid and gesture.corner and not gesture.armed:
            return gesture.started + self.hold
        return None

    def track_position(self, gesture, x, y):
        distance = (x - gesture.x) ** 2 + (y - gesture.y) ** 2
        if (
            distance > self.movement**2
            or self.layout.is_toggle(x, y) != gesture.corner
            or self.layout.key_at(x, y) != gesture.key
        ):
            gesture.valid = False

    def feed(self, frame, now):
        self.tick(now)
        contacts = frame["contacts"]
        if frame.get("cancelled") or frame["physical_click"] or len(contacts) > 1:
            self.gesture = None
            self.blocked = bool(contacts) or frame["physical_click"]
            return None
        if self.gesture is not None:
            for sample in frame.get("samples", ()):
                if sample["tracking_id"] == self.gesture.tracking_id:
                    self.track_position(self.gesture, sample["x"], sample["y"])
        if not contacts:
            gesture = self.gesture
            self.gesture = None
            if self.blocked:
                self.blocked = False
                return None
            if gesture is None or not gesture.valid:
                return None
            if gesture.corner:
                return "toggle" if gesture.armed else None
            if self.enabled and now - gesture.started <= self.tap_limit:
                return gesture.key
            return None
        if self.blocked:
            return None
        contact = contacts[0]
        x, y = contact["x"], contact["y"]
        if x is None or y is None:
            self.gesture = None
            self.blocked = True
            return None
        if self.gesture is None:
            self.gesture = Gesture(
                contact["tracking_id"],
                x,
                y,
                now,
                self.layout.is_toggle(x, y),
                self.layout.key_at(x, y),
            )
        gesture = self.gesture
        if contact["tracking_id"] != gesture.tracking_id:
            self.gesture = None
            self.blocked = True
            return None
        self.track_position(gesture, x, y)
        return None


class VirtualKeyboard:
    def __init__(self):
        self.fd = None
        self.created = False
        self.held = ()
        try:
            self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            info = os.fstat(self.fd)
            expected = Path("/sys/class/misc/uinput/dev").read_text().strip()
            actual = f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}"
            if not stat.S_ISCHR(info.st_mode) or actual != expected:
                raise ValueError("Opened device is not the kernel uinput device")
            fcntl.ioctl(self.fd, UI_SET_EVBIT, 0)
            fcntl.ioctl(self.fd, UI_SET_EVBIT, 1)
            # Advertise a standard keyboard for libinput device classification.
            for code in range(1, 59):
                fcntl.ioctl(self.fd, UI_SET_KEYBIT, code)
            setup = struct.pack(
                "=HHHH80sI", 6, 0, 0, 1, b"TacPad ASUP1411 NumberPad", 0
            )
            fcntl.ioctl(self.fd, UI_DEV_SETUP, setup)
            fcntl.ioctl(self.fd, UI_DEV_CREATE)
            self.created = True
        except BaseException:
            self.close()
            raise

    def write(self, events):
        data = b"".join(
            probe.INPUT_EVENT.pack(0, 0, event_type, code, value)
            for event_type, code, value in events
        )
        if os.write(self.fd, data) != len(data):
            raise OSError("Short write to the virtual keyboard")

    def emit(self, key):
        self.held = KEYS[key]
        self.write([(1, code, 1) for code in self.held] + [(0, 0, 0)])
        self.write([(1, code, 0) for code in reversed(self.held)] + [(0, 0, 0)])
        self.held = ()

    def close(self):
        if self.fd is None:
            return
        try:
            if self.created:
                try:
                    if self.held:
                        self.write(
                            [(1, code, 0) for code in reversed(self.held)] + [(0, 0, 0)]
                        )
                finally:
                    fcntl.ioctl(self.fd, UI_DEV_DESTROY)
        finally:
            os.close(self.fd)
            self.fd = None
            self.created = False
            self.held = ()


def synchronize(fd, axes, deadline=None):
    limit = boottime() + 5 if deadline is None else min(deadline, boottime() + 5)
    quiet_since = time.monotonic()
    count = axes[probe.ABS_MT_SLOT]["max"] + 1
    while boottime() < limit:
        ready, _, _ = select.select([fd], [], [], max(0, min(0.15, limit - boottime())))
        if ready:
            if not os.read(fd, probe.INPUT_EVENT.size * 64):
                raise OSError("Touchpad disconnected")
            quiet_since = time.monotonic()
            continue
        if time.monotonic() - quiet_since < 0.15:
            continue
        tracking = probe.slot_values(fd, probe.ABS_MT_TRACKING_ID, count)
        buttons = probe.evdev_read(fd, 0x18, 96)
        if any(value >= 0 for value in tracking) or probe.has_bit(buttons, 0x110):
            continue
        frames = probe.TouchFrames(count, probe.axis_info(fd, probe.ABS_MT_SLOT)["value"])
        for code, field in (
            (probe.ABS_MT_POSITION_X, "x"),
            (probe.ABS_MT_POSITION_Y, "y"),
        ):
            for slot, value in zip(frames.slots, probe.slot_values(fd, code, count)):
                slot[field] = value
        if select.select([fd], [], [], 0)[0]:
            quiet_since = time.monotonic()
            continue
        return frames
    raise TimeoutError("No quiet all-fingers-up boundary. Stop and retry")


def boottime():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def check_suspend(offset):
    if boottime() - time.monotonic() - offset > 0.1:
        raise OSError("Suspend detected. Restart TacPad before using it")


def runtime_active(deadline, boot_offset):
    if deadline is not None and boottime() >= deadline:
        return False
    check_suspend(boot_offset)
    return True


def set_indicator(indicator, enabled):
    try:
        indicator.set(enabled)
    except BaseException as exc:
        state = "ON" if enabled else "OFF"
        print(
            f"WARNING: indicator {state} request failed: {exc}. Treat its hardware state as uncertain.",
            file=sys.stderr,
            flush=True,
        )
        raise


def run(layout, seconds=None, hold=0.7, dry_run=False, with_indicator=False):
    devices = probe.discover()
    if len(devices) != 1:
        raise ValueError("Expect exactly one ASUP1411 093A:200B touchpad")
    fd = os.open(devices[0]["event"], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    source_open = True
    keyboard = None
    indicator = None
    grabbed = False
    try:
        axes = probe.validate_fd(fd, devices[0])
        layout.validate_axes(axes)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.ioctl(fd, EVIOCSCLOCKID, struct.pack("=i", time.CLOCK_MONOTONIC))
        if not dry_run:
            keyboard = VirtualKeyboard()
            if with_indicator:
                indicator = hid_indicator.HIDIndicator(devices[0])
        deadline = None if seconds is None else boottime() + seconds
        boot_offset = boottime() - time.monotonic()
        print("Lift all fingers. Wait for OFF before touching the pad.", flush=True)
        frames = synchronize(fd, axes, deadline)
        if not runtime_active(deadline, boot_offset):
            return
        if indicator is not None:
            set_indicator(indicator, False)
            frames = synchronize(fd, axes, deadline)
            if not runtime_active(deadline, boot_offset):
                return
        engine = TouchEngine(layout, hold)
        engine.reset(False)
        stop_hint = (
            "Stop with Ctrl+C."
            if seconds is None
            else f"Stop with Ctrl+C. Automatic stop in {seconds:g}s."
        )
        print(
            f"OFF. Hold ON/OFF for {hold:g}s, then lift. "
            f"{'DRY RUN: no grab or key injection. ' if dry_run else ''}"
            f"{stop_hint}",
            flush=True,
        )
        pending = b""
        while deadline is None or boottime() < deadline:
            check_suspend(boot_offset)
            now = time.monotonic()
            engine.tick(now)
            wait = 0.5 if deadline is None else min(0.5, deadline - boottime())
            if engine.next_timer() is not None:
                wait = min(wait, engine.next_timer() - now)
            ready, _, _ = select.select([fd], [], [], max(0, wait))
            check_suspend(boot_offset)
            if deadline is not None and boottime() >= deadline:
                break
            if not ready:
                continue
            chunk = os.read(fd, probe.INPUT_EVENT.size * 64)
            if not chunk:
                raise OSError("Touchpad disconnected")
            pending += chunk
            while len(pending) >= probe.INPUT_EVENT.size:
                sec, usec, event_type, code, value = probe.INPUT_EVENT.unpack_from(pending)
                pending = pending[probe.INPUT_EVENT.size :]
                frame = frames.feed(event_type, code, value)
                if frame is None:
                    continue
                action = engine.feed(frame, sec + usec / 1_000_000)
                if action is not None and not runtime_active(deadline, boot_offset):
                    return
                if action == "toggle":
                    enabled = not engine.enabled
                    if not dry_run:
                        fcntl.ioctl(fd, EVIOCGRAB, int(enabled))
                        grabbed = enabled
                    frames = synchronize(fd, axes, deadline)
                    if not runtime_active(deadline, boot_offset):
                        return
                    if indicator is not None:
                        set_indicator(indicator, enabled)
                        frames = synchronize(fd, axes, deadline)
                        if not runtime_active(deadline, boot_offset):
                            return
                    engine.reset(enabled)
                    pending = b""
                    print("ON" if enabled else "OFF", flush=True)
                    break
                if action is not None:
                    if keyboard is not None:
                        keyboard.emit(action)
                    print(f"KEY {action}", flush=True)
        print("Time limit reached.", flush=True)
    finally:
        try:
            if grabbed:
                try:
                    fcntl.ioctl(fd, EVIOCGRAB, 0)
                except BaseException:
                    try:
                        os.close(fd)
                    finally:
                        source_open = False
                    raise
        finally:
            try:
                if keyboard is not None:
                    keyboard.close()
            finally:
                try:
                    if indicator is not None:
                        try:
                            indicator.close()
                        except BaseException as exc:
                            print(
                                f"WARNING: indicator shutdown failed: {exc}. Its state is uncertain.",
                                file=sys.stderr,
                                flush=True,
                            )
                            raise
                finally:
                    if source_open:
                        os.close(fd)
                    print("Stopped. Touchpad released.", flush=True)


def bounded_number(minimum, maximum):
    def convert(value):
        number = float(value)
        if not minimum <= number <= maximum:
            raise argparse.ArgumentTypeError(f"Use a value from {minimum} to {maximum}")
        return number

    return convert


def interrupted(signum, frame):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--seconds",
        type=bounded_number(1, 3600),
        default=None,
        help="Optional automatic stop timeout in seconds (default: run until stopped)",
    )
    parser.add_argument("--hold", type=bounded_number(0.3, 3), default=0.7)
    parser.add_argument("--layout", type=Path, default=Path(__file__).with_name("layout.json"))
    parser.add_argument("--dry-run", action="store_true")
    indicators = parser.add_mutually_exclusive_group()
    indicators.add_argument(
        "--indicator",
        action="store_true",
        help="Control the tested ASUP1411 status light with the TacPad mode",
    )
    indicators.add_argument(
        "--no-indicator",
        action="store_true",
        help="Leave the physical indicator unchanged and use software-only mode",
    )
    args = parser.parse_args()
    previous_handler = signal.signal(signal.SIGTERM, interrupted)
    try:
        layout = Layout(json.loads(args.layout.read_text()))
        run(layout, args.seconds, args.hold, args.dry_run, args.indicator)
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"{exc}\n")
    finally:
        signal.signal(signal.SIGTERM, previous_handler)
    return 0


if __name__ == "__main__":
    sys.exit(main())
