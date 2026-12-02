import argparse
import os
from pathlib import Path
import stat
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import tacpad_probe as probe


class DescriptorTests(unittest.TestCase):
    def test_report_sizes_include_id_and_round_partial_bytes(self):
        descriptor = bytes.fromhex("85 0d 75 08 95 04 b1 02 85 01 75 01 95 03 81 02")
        sizes = probe.report_sizes(descriptor)
        self.assertEqual(sizes["feature"]["0x0d"]["total_bytes"], 5)
        self.assertEqual(sizes["input"]["0x01"]["total_bytes"], 2)

    def test_report_without_id(self):
        sizes = probe.report_sizes(bytes.fromhex("75 08 95 02 91 02"))
        self.assertEqual(sizes["output"]["0x00"]["total_bytes"], 2)

    def test_global_push_pop(self):
        descriptor = bytes.fromhex("85 01 75 08 95 02 a4 95 04 81 02 b4 81 02")
        self.assertEqual(
            probe.report_sizes(descriptor)["input"]["0x01"]["payload_bits"], 48
        )

    def test_truncated_items(self):
        for descriptor in (b"\x76\x01", b"\xfe", b"\xfe\x02\x00\x01", b"\xb4"):
            with self.subTest(descriptor=descriptor), self.assertRaises(ValueError):
                probe.report_sizes(descriptor)

    def test_long_item(self):
        sizes = probe.report_sizes(bytes.fromhex("fe 02 00 11 22 75 08 95 01 81 02"))
        self.assertEqual(sizes["input"]["0x00"]["total_bytes"], 1)

    def test_default_inspection_never_opens_device_nodes(self):
        with (
            patch.object(probe, "discover", return_value=[{"name": "fixture"}]),
            patch.object(probe.os, "open", side_effect=AssertionError("device access")),
            patch.object(probe.fcntl, "ioctl", side_effect=AssertionError("ioctl")),
            patch("sys.argv", ["tacpad_probe.py"]),
            patch("builtins.print"),
        ):
            self.assertEqual(probe.main(), 0)

    def test_missing_device_fails_closed(self):
        with (
            patch.object(probe, "SYS_INPUT", Path("/nonexistent-numberpad-fixture")),
            patch.object(probe.os, "open", side_effect=AssertionError("device access")),
        ):
            self.assertEqual(probe.discover(), [])


class FrameTests(unittest.TestCase):
    def test_frame_boundary_and_release(self):
        frames = probe.TouchFrames(2)
        for code, value in ((0x39, 4), (0x35, 100), (0x36, 200)):
            self.assertIsNone(frames.feed(3, code, value))
        self.assertEqual(
            frames.feed(0, 0, 0)["contacts"],
            [{"slot": 0, "tracking_id": 4, "x": 100, "y": 200}],
        )
        frames.feed(3, 0x39, -1)
        self.assertEqual(frames.feed(0, 0, 0)["contacts"], [])

    def test_multiple_slots_keep_their_coordinates(self):
        frames = probe.TouchFrames(2)
        for code, value in (
            (0x39, 1), (0x35, 10), (0x36, 20),
            (0x2F, 1), (0x39, 2), (0x35, 30), (0x36, 40),
        ):
            frames.feed(3, code, value)
        contacts = frames.feed(0, 0, 0)["contacts"]
        self.assertEqual([contact["x"] for contact in contacts], [10, 30])

    def test_physical_click(self):
        frames = probe.TouchFrames(1)
        frames.feed(1, 0x110, 1)
        self.assertTrue(frames.feed(0, 0, 0)["physical_click"])

    def test_event_loss_stops_monitor(self):
        with self.assertRaisesRegex(ValueError, "SYN_DROPPED"):
            probe.TouchFrames(1).feed(0, 3, 0)

    def test_invalid_slot(self):
        for slot in (-1, 2):
            with self.subTest(slot=slot), self.assertRaises(ValueError):
                probe.TouchFrames(2).feed(3, 0x2F, slot)

    def test_bounded_duration(self):
        self.assertEqual(probe.duration("20"), 20)
        for value in ("0", "61", "nan", "inf"):
            with self.subTest(value=value), self.assertRaises(argparse.ArgumentTypeError):
                probe.duration(value)


class IoctlTests(unittest.TestCase):
    def test_query_request_and_mutable_buffer(self):
        def ioctl(fd, request, buffer):
            self.assertEqual(fd, 42)
            self.assertEqual(request, 0x80084502)
            buffer[:] = probe.INPUT_ID.pack(0x18, 0x093A, 0x200B, 0x100)

        with patch.object(probe.fcntl, "ioctl", side_effect=ioctl):
            result = probe.evdev_read(42, 2, 8)
        self.assertEqual(probe.INPUT_ID.unpack(result)[:3], probe.EXPECTED_ID)

    def test_slot_query_layout(self):
        def ioctl(fd, request, buffer):
            self.assertEqual(request, 0x8018450A)
            self.assertEqual(struct.unpack_from("=i", buffer)[0], 0x39)
            buffer[4:] = struct.pack("=5i", -1, 3, -1, -1, -1)

        with patch.object(probe.fcntl, "ioctl", side_effect=ioctl):
            self.assertEqual(probe.slot_values(42, 0x39, 5), (-1, 3, -1, -1, -1))

    def bits(self, length, *codes):
        buffer = bytearray(length)
        for code in codes:
            buffer[code // 8] |= 1 << (code % 8)
        return buffer

    def query(self, fd, number, length):
        if number == 2:
            return probe.INPUT_ID.pack(*probe.EXPECTED_ID, 0x100)
        if number == 6:
            return b"ASUP1411:00 093A:200B Touchpad\0"
        if number == 0x20:
            return self.bits(length, 0, 1, 3)
        if number == 0x21:
            return self.bits(length, 0x14A)
        if number == 0x23:
            return self.bits(length, 0x2F, 0x35, 0x36, 0x39)
        if number >= 0x40:
            maximum = {0x6F: 4, 0x75: 3212, 0x76: 2219, 0x79: 65535}[number]
            return probe.ABS_INFO.pack(0, 0, maximum, 0, 0, 0)
        self.fail(f"Unexpected query: {number}")

    def validate(self, *, mode=stat.S_IFCHR, number="13:73", query=None, parent=None):
        device = {
            "device_number": number,
            "sysfs": "/sys/fixture/touchpad",
            "name": "ASUP1411:00 093A:200B Touchpad",
        }
        info = SimpleNamespace(st_mode=mode, st_rdev=os.makedev(13, 73))
        with (
            patch.object(probe.os, "fstat", return_value=info),
            patch.object(Path, "resolve", return_value=Path(parent or device["sysfs"])),
            patch.object(probe, "evdev_read", side_effect=query or self.query),
        ):
            return probe.validate_fd(42, device)

    def test_validated_touchpad_axes(self):
        self.assertEqual(self.validate()[0x35]["max"], 3212)

    def test_fail_closed_on_device_swap(self):
        with self.assertRaisesRegex(ValueError, "changed while opening"):
            self.validate(number="13:74")

    def test_fail_closed_on_non_character_device(self):
        with self.assertRaisesRegex(ValueError, "non-character"):
            self.validate(mode=stat.S_IFREG)

    def test_fail_closed_on_wrong_hid_parent(self):
        with self.assertRaisesRegex(ValueError, "HID parent"):
            self.validate(parent="/sys/fixture/keyboard")

    def test_fail_closed_on_wrong_identity(self):
        def wrong_id(fd, number, length):
            if number == 2:
                return probe.INPUT_ID.pack(3, 0x093A, 0x200B, 0x100)
            return self.query(fd, number, length)

        with self.assertRaisesRegex(ValueError, "does not match ASUP1411"):
            self.validate(query=wrong_id)

    def test_fail_closed_on_sibling_keyboard(self):
        def wrong_name(fd, number, length):
            if number == 6:
                return b"ASUP1411:00 093A:200B Keyboard\0"
            return self.query(fd, number, length)

        with self.assertRaisesRegex(ValueError, "unexpected input name"):
            self.validate(query=wrong_name)


if __name__ == "__main__":
    unittest.main()
