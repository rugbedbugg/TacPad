import argparse
from contextlib import ExitStack
from pathlib import Path
import unittest
from unittest.mock import Mock, call, patch

import tacpad_indicator as indicator


class IndicatorTests(unittest.TestCase):
    def led(self):
        led = object.__new__(indicator.StatusLED)
        led.path = Path("/sys/fixture/led")
        led.original = {"brightness": 0, "trigger": "kbd-numlock"}
        led.dirty = False
        led.fds = {"brightness": 41, "trigger": 42}
        led.resources = ExitStack()
        for fd in led.fds.values():
            led.resources.callback(lambda fd=fd: indicator.os.close(fd))
        led.state = Mock(return_value=led.original)
        return led

    def test_boolean_state_only(self):
        led = self.led()
        for value in (1, 0, "1", 2, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                led.set(value)

    def test_detach_trigger_before_setting_device_led(self):
        led = self.led()
        with patch.object(led, "write") as write:
            led.set(True)
        self.assertEqual(write.call_args_list, [call("trigger", "none"), call("brightness", 1)])
        self.assertTrue(led.dirty)

    def test_restore_brightness_before_trigger(self):
        led = self.led()
        led.dirty = True
        with (
            patch.object(led, "write") as write,
            patch.object(indicator.os, "close") as close,
        ):
            led.close()
        self.assertEqual(write.call_args_list, [call("brightness", 0), call("trigger", "kbd-numlock")])
        self.assertEqual(close.call_args_list, [call(42), call(41)])
        self.assertEqual(led.fds, {})

    def test_restore_trigger_even_if_brightness_restore_fails(self):
        led = self.led()
        led.dirty = True
        with (
            patch.object(led, "write", side_effect=[OSError("failed"), None]) as write,
            patch.object(indicator.os, "close") as close,
        ):
            with self.assertRaises(OSError):
                led.close()
        self.assertEqual(write.call_args_list[-1], call("trigger", "kbd-numlock"))
        self.assertEqual(close.call_count, 2)

    def test_failed_first_write_still_marks_state_for_restoration(self):
        led = self.led()
        with patch.object(led, "write", side_effect=OSError("failed")):
            with self.assertRaises(OSError):
                led.set(True)
        self.assertTrue(led.dirty)

    def test_unchanged_state_is_not_written_on_close(self):
        led = self.led()
        with patch.object(led, "write") as write, patch.object(indicator.os, "close"):
            led.close()
        write.assert_not_called()

    def test_restored_automatic_trigger_may_change_brightness(self):
        led = self.led()
        led.dirty = True
        final = {"brightness": 1, "trigger": "kbd-numlock"}
        led.state.return_value = final
        with patch.object(led, "write"), patch.object(indicator.os, "close"):
            self.assertEqual(led.close(), final)

    def test_manual_brightness_must_return_to_saved_value(self):
        led = self.led()
        led.dirty = True
        led.original["trigger"] = "none"
        led.state.return_value = {"brightness": 1, "trigger": "none"}
        with patch.object(led, "write"), patch.object(indicator.os, "close"):
            with self.assertRaisesRegex(OSError, "Manual LED brightness"):
                led.close()

    def test_close_attempts_every_fd_even_if_one_close_fails(self):
        led = self.led()
        with patch.object(indicator.os, "close", side_effect=[OSError("close failed"), None]) as close:
            with self.assertRaises(OSError):
                led.close()
        self.assertEqual(close.call_count, 2)
        self.assertEqual(led.fds, {})

    def test_only_one_bracketed_trigger_is_accepted(self):
        self.assertEqual(
            indicator.parse_state("0\n", "1\n", "none [kbd-numlock] other"),
            {"brightness": 0, "trigger": "kbd-numlock"},
        )
        for triggers in ("none kbd-numlock", "[none] [kbd-numlock]"):
            with self.subTest(triggers=triggers), self.assertRaises(ValueError):
                indicator.parse_state("0", "1", triggers)

    def test_write_rewinds_and_checks_full_write(self):
        led = self.led()
        with (
            patch.object(indicator.os, "lseek") as seek,
            patch.object(indicator.os, "write", return_value=2) as write,
        ):
            led.write("brightness", 1)
        seek.assert_called_once_with(41, 0, indicator.os.SEEK_SET)
        write.assert_called_once_with(41, b"1\n")
        with (
            patch.object(indicator.os, "lseek"),
            patch.object(indicator.os, "write", return_value=1),
        ):
            with self.assertRaisesRegex(OSError, "Short write"):
                led.write("brightness", 1)

    def test_duration_is_bounded(self):
        self.assertEqual(indicator.duration("3"), 3)
        for value in ("0", "6", "nan", "inf"):
            with self.subTest(value=value), self.assertRaises(argparse.ArgumentTypeError):
                indicator.duration(value)

    def test_inspection_never_opens_writable_attributes(self):
        with (
            patch.object(indicator.probe, "discover", return_value=[{}]),
            patch.object(indicator, "discover_led", return_value=Path("/sys/fixture/led")),
            patch.object(indicator, "read_state", return_value={"brightness": 0, "trigger": "kbd-numlock"}),
            patch.object(indicator, "StatusLED", side_effect=AssertionError("LED write access")),
            patch("sys.argv", ["tacpad_indicator.py"]),
            patch("builtins.print"),
        ):
            self.assertEqual(indicator.main(), 0)


if __name__ == "__main__":
    unittest.main()
