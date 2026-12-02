import hashlib
import os
from pathlib import Path
import stat
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch

import tacpad_hid_indicator as indicator


class ValidationTests(unittest.TestCase):
    def device(self):
        return {
            "path": "/dev/hidraw2",
            "parent": "/sys/fixture/hid",
            "device_number": "244:2",
            "descriptor_sha256": hashlib.sha256(b"fixture").hexdigest(),
        }

    def query(self, fd, request, length, initial=b""):
        if request == indicator.HIDIOCGRAWINFO:
            return struct.pack("=IHH", *indicator.probe.EXPECTED_ID)
        if request == indicator.HIDIOCGRDESCSIZE:
            return struct.pack("=I", 7)
        if request == indicator.HIDIOCGRDESC:
            self.assertEqual(length, 4100)
            self.assertEqual(initial, struct.pack("=I", 7))
            return struct.pack("=I", 7) + b"fixture" + bytes(4089)
        self.fail("Unexpected ioctl query")

    def validate(self, identity=None, parent=None, digest=None):
        device = self.device()
        info = SimpleNamespace(st_mode=stat.S_IFCHR, st_rdev=os.makedev(244, 2))

        def query(fd, request, length, initial=b""):
            if identity is not None and request == indicator.HIDIOCGRAWINFO:
                return struct.pack("=IHH", *identity)
            return self.query(fd, request, length, initial)

        with (
            patch.object(indicator.os, "fstat", return_value=info),
            patch.object(Path, "resolve", return_value=Path(parent or device["parent"])),
            patch.object(indicator, "query", side_effect=query),
            patch.object(indicator, "DESCRIPTOR_SHA256", digest or device["descriptor_sha256"]),
        ):
            indicator.validate(42, device)

    def test_opened_device_identity_and_cached_descriptor(self):
        self.validate()

    def test_wrong_identity_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "not ASUP1411"):
            self.validate(identity=(0x18, 0x093A, 0x300C))

    def test_wrong_hid_parent_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "wrong HID parent"):
            self.validate(parent="/sys/fixture/another-hid")

    def test_changed_descriptor_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "descriptor changed"):
            self.validate(digest="not-the-expected-digest")

    def test_failed_validation_never_sends_a_report(self):
        with (
            patch.object(indicator, "discover", return_value=self.device()),
            patch.object(indicator.os, "open", return_value=42),
            patch.object(indicator, "validate", side_effect=ValueError("identity")),
            patch.object(indicator.HIDIndicator, "send") as send,
            patch.object(indicator.os, "close") as close,
        ):
            with self.assertRaises(ValueError):
                indicator.HIDIndicator({})
        send.assert_not_called()
        close.assert_called_once_with(42)


class IndicatorTests(unittest.TestCase):
    def device(self):
        device = object.__new__(indicator.HIDIndicator)
        device.fd = 42
        device.may_be_on = False
        device.off_attempted = False
        return device

    def test_only_two_fixed_payloads_are_possible(self):
        device = self.device()
        with patch.object(indicator.fcntl, "ioctl", return_value=5) as ioctl:
            device.set(True)
            device.set(False)
        self.assertEqual(
            [bytes(c.args[2]) for c in ioctl.call_args_list],
            [bytes.fromhex("0d140301ad"), bytes.fromhex("0d140300ad")],
        )
        for value in (1, 0, 0x60, 0x61, 0x11, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                device.set(value)

    def test_on_failure_still_attempts_off(self):
        device = self.device()
        with (
            patch.object(device, "send", side_effect=[OSError("on failed"), None]) as send,
            patch.object(indicator.os, "close") as close,
        ):
            with self.assertRaises(OSError):
                device.set(True)
            device.close()
        self.assertEqual(send.call_args_list, [call(True), call(False)])
        close.assert_called_once_with(42)

    def test_off_failure_still_closes_fd(self):
        device = self.device()
        device.may_be_on = True
        with (
            patch.object(device, "send", side_effect=OSError("off failed")),
            patch.object(indicator.os, "close") as close,
        ):
            with self.assertRaises(OSError):
                device.close()
        close.assert_called_once_with(42)
        self.assertIsNone(device.fd)

    def test_no_report_is_sent_without_any_set_attempt(self):
        device = self.device()
        with patch.object(device, "send") as send, patch.object(indicator.os, "close"):
            device.close()
        send.assert_not_called()

    def test_off_success_does_not_send_a_duplicate_on_close(self):
        device = self.device()
        with patch.object(device, "send") as send, patch.object(indicator.os, "close"):
            device.set(False)
            device.close()
        send.assert_called_once_with(False)

    def test_off_only_failure_is_not_retried(self):
        device = self.device()
        with (
            patch.object(device, "send", side_effect=OSError("off failed")) as send,
            patch.object(indicator.os, "close"),
        ):
            with self.assertRaises(OSError):
                device.set(False)
            device.close()
        send.assert_called_once_with(False)

    def test_failed_explicit_off_after_on_is_not_retried_during_close(self):
        device = self.device()
        with (
            patch.object(device, "send", side_effect=[None, OSError("off failed")]) as send,
            patch.object(indicator.os, "close"),
        ):
            device.set(True)
            with self.assertRaises(OSError):
                device.set(False)
            device.close()
        self.assertEqual(send.call_args_list, [call(True), call(False)])

    def test_new_on_cycle_rearms_one_off_attempt(self):
        device = self.device()
        with patch.object(device, "send") as send, patch.object(indicator.os, "close"):
            device.set(True)
            device.set(False)
            device.set(True)
            device.close()
        self.assertEqual(send.call_args_list, [call(True), call(False), call(True), call(False)])

    def test_repeated_close_sends_nothing_more(self):
        device = self.device()
        with patch.object(device, "send") as send, patch.object(indicator.os, "close") as close:
            device.set(True)
            device.close()
            device.close()
        self.assertEqual(send.call_args_list, [call(True), call(False)])
        close.assert_called_once_with(42)

    def test_short_report_is_a_failure(self):
        device = self.device()
        with patch.object(indicator.fcntl, "ioctl", return_value=4):
            with self.assertRaisesRegex(OSError, "full indicator"):
                device.set(True)
        self.assertTrue(device.may_be_on)

    def test_inspection_never_opens_hidraw(self):
        with (
            patch.object(indicator.probe, "discover", return_value=[{}]),
            patch.object(indicator, "discover", return_value={"path": "/dev/hidraw2"}),
            patch.object(indicator.os, "open", side_effect=AssertionError("device open")),
            patch("sys.argv", ["tacpad_hid_indicator.py"]),
            patch("builtins.print"),
        ):
            self.assertEqual(indicator.main(), 0)

    def test_pulse_requires_explicit_opt_in(self):
        with (
            patch("sys.argv", ["tacpad_hid_indicator.py", "--pulse"]),
            patch.object(indicator, "test_indicator") as pulse,
            patch("sys.stderr"),
        ):
            with self.assertRaises(SystemExit):
                indicator.main()
        pulse.assert_not_called()


class PulseTests(unittest.TestCase):
    def device(self):
        device = object.__new__(indicator.HIDIndicator)
        device.fd = 42
        device.may_be_on = False
        device.off_attempted = False
        return device

    def test_validation_failure_closes_input_without_opening_hidraw(self):
        with (
            patch.object(indicator.os, "open", return_value=55),
            patch.object(indicator.os, "close") as close,
            patch.object(indicator.probe, "validate_fd", side_effect=ValueError("wrong device")),
            patch.object(indicator, "HIDIndicator") as hid,
        ):
            with self.assertRaises(ValueError):
                indicator.test_indicator({"event": "/dev/input/event9"}, 3)
        hid.assert_not_called()
        close.assert_called_once_with(55)

    def test_busy_lock_fails_before_hidraw_open(self):
        with (
            patch.object(indicator.os, "open", return_value=55),
            patch.object(indicator.os, "close") as close,
            patch.object(indicator.probe, "validate_fd"),
            patch.object(indicator.fcntl, "flock", side_effect=BlockingIOError()),
            patch.object(indicator, "HIDIndicator") as hid,
        ):
            with self.assertRaisesRegex(OSError, "Stop the NumberPad"):
                indicator.test_indicator({"event": "/dev/input/event9"}, 3)
        hid.assert_not_called()
        close.assert_called_once_with(55)

    def test_interruption_sends_off_and_closes_both_fds(self):
        device = self.device()
        with (
            patch.object(indicator.os, "open", return_value=55),
            patch.object(indicator.os, "close") as close,
            patch.object(indicator.probe, "validate_fd"),
            patch.object(indicator.fcntl, "flock"),
            patch.object(indicator, "HIDIndicator", return_value=device),
            patch.object(device, "send") as send,
            patch.object(indicator.time, "sleep", side_effect=KeyboardInterrupt()),
            patch("builtins.print"),
        ):
            with self.assertRaises(KeyboardInterrupt):
                indicator.test_indicator({"event": "/dev/input/event9"}, 3)
        self.assertEqual(send.call_args_list, [call(True), call(False)])
        self.assertEqual(close.call_args_list, [call(42), call(55)])

    def test_on_and_off_failures_are_logged_separately(self):
        device = self.device()
        with (
            patch.object(indicator.os, "open", return_value=55),
            patch.object(indicator.os, "close") as close,
            patch.object(indicator.probe, "validate_fd"),
            patch.object(indicator.fcntl, "flock"),
            patch.object(indicator, "HIDIndicator", return_value=device),
            patch.object(device, "send", side_effect=[OSError("on failed"), OSError("off failed")]) as send,
            patch("builtins.print") as output,
        ):
            with self.assertRaisesRegex(OSError, "off failed"):
                indicator.test_indicator({"event": "/dev/input/event9"}, 3)
        self.assertEqual(send.call_args_list, [call(True), call(False)])
        self.assertEqual(close.call_args_list, [call(42), call(55)])
        messages = [c.args[0] for c in output.call_args_list]
        self.assertTrue(any("ON request failed" in line for line in messages))
        self.assertTrue(any("OFF or cleanup failed" in line for line in messages))
        self.assertFalse(any("OFF accepted" in line for line in messages))

    def test_hidraw_close_failure_still_closes_input_fd(self):
        device = self.device()
        with (
            patch.object(indicator.os, "open", return_value=55),
            patch.object(indicator.os, "close", side_effect=[OSError("close failed"), None]) as close,
            patch.object(indicator.probe, "validate_fd"),
            patch.object(indicator.fcntl, "flock"),
            patch.object(indicator, "HIDIndicator", return_value=device),
            patch.object(device, "send") as send,
            patch.object(indicator.time, "sleep"),
            patch("builtins.print"),
        ):
            with self.assertRaisesRegex(OSError, "close failed"):
                indicator.test_indicator({"event": "/dev/input/event9"}, 3)
        self.assertEqual(send.call_args_list, [call(True), call(False)])
        self.assertEqual(close.call_args_list, [call(42), call(55)])


if __name__ == "__main__":
    unittest.main()
