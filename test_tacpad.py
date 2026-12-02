from contextlib import ExitStack
import itertools
import json
from pathlib import Path
import struct
import unittest
from unittest.mock import Mock, call, patch

import tacpad


def frame(*contacts, clicked=False):
    return {"contacts": list(contacts), "physical_click": clicked}


def touch(x, y, tracking_id=1):
    return {"slot": 0, "tracking_id": tracking_id, "x": x, "y": y}


def layout():
    return tacpad.Layout(
        json.loads(Path(__file__).with_name("layout.json").read_text())
    )


class LayoutTests(unittest.TestCase):
    def test_calibrated_points(self):
        grid = layout()
        for key, x, y in (("7", 295, 533), ("9", 1652, 445), ("0", 291, 2049), ("=", 2955, 2079)):
            with self.subTest(key=key):
                self.assertEqual(grid.key_at(x, y), key)
        self.assertTrue(grid.is_toggle(3106, 111))
        self.assertIsNone(grid.key_at(3106, 111))

    def test_all_cell_centres(self):
        grid = layout()
        for row in range(4):
            for col in range(5):
                x = grid.left + (col + 0.5) * (grid.right - grid.left) / 5
                y = grid.top + (row + 0.5) * (grid.bottom - grid.top) / 4
                self.assertEqual(grid.key_at(x, y), grid.keys[row][col])

    def test_margins(self):
        grid = layout()
        for x, y in ((0, 500), (3100, 500), (500, 100), (500, 2200)):
            self.assertIsNone(grid.key_at(x, y))

    def test_fail_on_changed_ranges(self):
        with self.assertRaisesRegex(ValueError, "Recalibrate"):
            layout().validate_axes({0x35: {"min": 0, "max": 3000}})


class GestureTests(unittest.TestCase):
    def setUp(self):
        self.engine = tacpad.TouchEngine(layout())
        self.engine.reset(True)

    def test_simple_tap_emits_only_at_release(self):
        self.assertIsNone(self.engine.feed(frame(touch(295, 533)), 1))
        self.assertEqual(self.engine.feed(frame(), 1.1), "7")
        self.assertIsNone(self.engine.feed(frame(), 1.2))

    def test_off_does_not_emit(self):
        self.engine.reset(False)
        self.engine.feed(frame(touch(295, 533)), 1)
        self.assertIsNone(self.engine.feed(frame(), 1.1))

    def test_stationary_hold_only_toggles_after_release(self):
        self.engine.feed(frame(touch(3106, 111)), 1)
        self.assertEqual(self.engine.next_timer(), 1.7)
        self.engine.tick(1.8)
        self.assertTrue(self.engine.gesture.armed)
        self.assertIsNone(self.engine.next_timer())
        self.assertEqual(self.engine.feed(frame(), 1.9), "toggle")

    def test_short_corner_touch_never_types(self):
        self.engine.feed(frame(touch(3106, 111)), 1)
        self.assertIsNone(self.engine.feed(frame(), 1.1))

    def test_drag_is_not_a_key(self):
        self.engine.feed(frame(touch(295, 533)), 1)
        self.engine.feed(frame(touch(500, 533)), 1.1)
        self.assertIsNone(self.engine.feed(frame(), 1.2))

    def test_drag_out_and_back_does_not_rearm(self):
        self.engine.feed(frame(touch(3106, 111)), 1)
        self.engine.feed(frame(touch(2800, 111)), 1.1)
        self.engine.feed(frame(touch(3106, 111)), 1.5)
        self.engine.tick(2)
        self.assertIsNone(self.engine.feed(frame(), 2.1))

    def test_multitouch_cancels_until_all_up(self):
        self.engine.feed(frame(touch(295, 533)), 1)
        self.engine.feed(frame(touch(295, 533), touch(1652, 445, 2)), 1.1)
        self.engine.feed(frame(touch(295, 533)), 1.2)
        self.assertIsNone(self.engine.feed(frame(), 1.3))
        self.engine.feed(frame(touch(295, 533, 3)), 1.4)
        self.assertEqual(self.engine.feed(frame(), 1.5), "7")

    def test_click_cancels(self):
        self.engine.feed(frame(touch(295, 533)), 1)
        self.engine.feed(frame(touch(295, 533), clicked=True), 1.1)
        self.assertIsNone(self.engine.feed(frame(), 1.2))

    def test_click_release_before_finger_lift_stays_cancelled(self):
        self.engine.feed(frame(touch(2955, 2079), clicked=True), 1)
        self.engine.feed(frame(touch(2955, 2079)), 1.1)
        self.assertIsNone(self.engine.feed(frame(), 1.2))

    def test_armed_hold_can_still_be_cancelled(self):
        self.engine.feed(frame(touch(3106, 111)), 1)
        self.engine.tick(2)
        self.assertTrue(self.engine.gesture.armed)
        self.engine.feed(frame(touch(2800, 111)), 2.1)
        self.assertIsNone(self.engine.feed(frame(), 2.2))

    def test_backlogged_short_release_is_not_an_overdue_hold(self):
        self.engine.feed(frame(touch(3106, 111)), 1)
        self.engine.tick(10)
        self.assertIsNone(self.engine.feed(frame(), 1.1))

    def test_replaced_tracking_id_requires_all_up(self):
        self.engine.feed(frame(touch(295, 533)), 1)
        self.engine.feed(frame(touch(295, 533, 2)), 1.1)
        self.assertIsNone(self.engine.feed(frame(), 1.2))

    def test_long_non_corner_hold_is_not_a_key(self):
        self.engine.feed(frame(touch(295, 533)), 1)
        self.assertIsNone(self.engine.feed(frame(), 3))

    def test_startup_requires_all_up(self):
        engine = tacpad.TouchEngine(layout())
        engine.feed(frame(touch(295, 533)), 1)
        self.assertIsNone(engine.feed(frame(), 1.1))
        engine.reset(True)
        engine.feed(frame(touch(295, 533, 2)), 1.2)
        self.assertEqual(engine.feed(frame(), 1.3), "7")

    def test_key_at_margin_does_not_emit(self):
        self.engine.feed(frame(touch(20, 533)), 1)
        self.assertIsNone(self.engine.feed(frame(), 1.1))

    def test_first_fresh_tap_after_toggle_is_not_lost(self):
        self.engine.feed(frame(touch(3106, 111)), 1)
        self.assertEqual(self.engine.feed(frame(), 1.8), "toggle")
        self.engine.reset(True)
        self.engine.feed(frame(touch(295, 533, 2)), 2)
        self.assertEqual(self.engine.feed(frame(), 2.1), "7")

    def raw_sequence(self, ending):
        frames = tacpad.probe.TouchFrames(5)
        for code, value in ((0x39, 1), (0x35, 295), (0x36, 533)):
            frames.feed(3, code, value)
        self.engine.feed(frames.feed(0, 0, 0), 1)
        for event in ending:
            frames.feed(*event)
        return self.engine.feed(frames.feed(0, 0, 0), 1.1)

    def test_raw_click_press_and_release_within_release_frame(self):
        self.assertIsNone(self.raw_sequence([(1, 0x110, 1), (1, 0x110, 0), (3, 0x39, -1)]))

    def test_raw_movement_within_release_frame(self):
        self.assertIsNone(self.raw_sequence([(3, 0x35, 1000), (3, 0x39, -1)]))

    def test_raw_movement_out_and_back_within_release_frame(self):
        self.assertIsNone(self.raw_sequence([(3, 0x35, 1000), (3, 0x35, 295), (3, 0x39, -1)]))

    def test_raw_second_contact_replaced_in_release_frame(self):
        self.assertIsNone(self.raw_sequence([
            (3, 0x39, -1), (3, 0x39, 2), (3, 0x39, -1),
        ]))

    def test_raw_second_contact_enters_and_leaves_in_release_frame(self):
        self.assertIsNone(self.raw_sequence([
            (3, 0x2F, 1), (3, 0x39, 2), (3, 0x39, -1),
            (3, 0x2F, 0), (3, 0x39, -1),
        ]))

    def test_clean_tap_after_cancelled_all_up_frame_is_not_lost(self):
        self.assertIsNone(self.raw_sequence([
            (1, 0x110, 1), (1, 0x110, 0), (3, 0x39, -1),
        ]))
        self.engine.feed(frame(touch(295, 533, 2)), 1.2)
        self.assertEqual(self.engine.feed(frame(), 1.3), "7")

    def test_clean_corner_hold_after_cancelled_all_up_frame_is_not_lost(self):
        self.assertIsNone(self.raw_sequence([
            (1, 0x110, 1), (1, 0x110, 0), (3, 0x39, -1),
        ]))
        self.engine.feed(frame(touch(3106, 111, 2)), 1.2)
        self.assertEqual(self.engine.feed(frame(), 2), "toggle")


class KeyboardTests(unittest.TestCase):
    def keyboard(self):
        keyboard = object.__new__(tacpad.VirtualKeyboard)
        keyboard.fd = 42
        keyboard.created = True
        keyboard.held = ()
        return keyboard

    def test_paired_shifted_key(self):
        keyboard = self.keyboard()
        with patch.object(tacpad.os, "write", side_effect=lambda fd, data: len(data)) as write:
            keyboard.emit("%")
        decoded = [
            list(tacpad.probe.INPUT_EVENT.iter_unpack(call.args[1]))
            for call in write.call_args_list
        ]
        self.assertEqual([event[2:] for event in decoded[0]], [(1, 42, 1), (1, 6, 1), (0, 0, 0)])
        self.assertEqual([event[2:] for event in decoded[1]], [(1, 6, 0), (1, 42, 0), (0, 0, 0)])
        self.assertEqual(keyboard.held, ())

    def test_partial_write_keeps_releases_for_cleanup(self):
        keyboard = self.keyboard()
        with patch.object(tacpad.os, "write", return_value=1):
            with self.assertRaisesRegex(OSError, "Short write"):
                keyboard.emit("%")
        self.assertEqual(keyboard.held, (42, 6))
        with (
            patch.object(keyboard, "write") as write,
            patch.object(tacpad.fcntl, "ioctl") as ioctl,
            patch.object(tacpad.os, "close") as close,
        ):
            keyboard.close()
        write.assert_called_once_with([(1, 6, 0), (1, 42, 0), (0, 0, 0)])
        ioctl.assert_called_once_with(42, tacpad.UI_DEV_DESTROY)
        close.assert_called_once_with(42)

    def test_destroy_and_close_even_if_release_fails(self):
        keyboard = self.keyboard()
        keyboard.held = (42,)
        with (
            patch.object(keyboard, "write", side_effect=OSError("write failed")),
            patch.object(tacpad.fcntl, "ioctl") as ioctl,
            patch.object(tacpad.os, "close") as close,
        ):
            with self.assertRaises(OSError):
                keyboard.close()
        ioctl.assert_called_once_with(42, tacpad.UI_DEV_DESTROY)
        close.assert_called_once_with(42)
        self.assertIsNone(keyboard.fd)

    def test_uinput_setup_abi(self):
        self.assertEqual(struct.calcsize("=HHHH80sI"), 92)
        self.assertEqual(tacpad.UI_DEV_SETUP, 0x40000000 | (92 << 16) | (ord("U") << 8) | 3)

    def test_only_whitelisted_keys_can_be_emitted(self):
        keyboard = self.keyboard()
        with patch.object(keyboard, "write") as write:
            with self.assertRaises(KeyError):
                keyboard.emit("arbitrary key")
        write.assert_not_called()

    def test_no_keypad_or_numlock_codes(self):
        self.assertNotIn(69, {code for keys in tacpad.KEYS.values() for code in keys})
        self.assertEqual(tacpad.KEYS["7"], (8,))


class RunnerTests(unittest.TestCase):
    def axes(self):
        return {
            0x2F: {"min": 0, "max": 4, "value": 0},
            0x35: {"min": 0, "max": 3212},
            0x36: {"min": 0, "max": 2219},
        }

    def events(self):
        events = [
            (100, 0, 3, 0x39, 1),
            (100, 0, 3, 0x35, 3106),
            (100, 0, 3, 0x36, 111),
            (100, 0, 0, 0, 0),
            (101, 0, 3, 0x39, -1),
            (101, 0, 0, 0, 0),
            (101, 1, 3, 0x39, 2),
            (101, 1, 3, 0x35, 295),
            (101, 1, 3, 0x36, 533),
            (101, 1, 0, 0, 0),
            (101, 100000, 3, 0x39, -1),
            (101, 100000, 0, 0, 0),
        ]
        return b"".join(tacpad.probe.INPUT_EVENT.pack(*event) for event in events)

    def mocked_run(
        self, *, dry_run=False, ioctl_effect=None, settling_error=False,
        with_indicator=True, indicator_set_effect=None, indicator_close_effect=None,
        indicator_open_effect=None, cycles=1, invalid_settle=None, normal_exit=False,
    ):
        with ExitStack() as stack:
            def mock(target, **kwargs):
                return stack.enter_context(patch(target, **kwargs))

            mock("tacpad.probe.discover", return_value=[{"event": "/dev/input/event9"}])
            mock("tacpad.probe.validate_fd", return_value=self.axes())
            mock("tacpad.os.open", return_value=42)
            mock("tacpad.os.read", return_value=self.events())
            closed = mock("tacpad.os.close")
            mock("tacpad.fcntl.flock")
            ioctl = mock("tacpad.fcntl.ioctl", side_effect=ioctl_effect)
            keyboard = mock("tacpad.VirtualKeyboard")
            self.indicator_factory = mock(
                "tacpad.hid_indicator.HIDIndicator", side_effect=indicator_open_effect
            )
            self.indicator_factory.return_value.set.side_effect = indicator_set_effect
            self.indicator_factory.return_value.close.side_effect = indicator_close_effect
            self.cleanup = Mock()
            self.cleanup.attach_mock(keyboard.return_value.close, "keyboard")
            self.cleanup.attach_mock(self.indicator_factory.return_value.close, "indicator")
            self.cleanup.attach_mock(closed, "input")
            output = mock("builtins.print")
            mock("tacpad.time.monotonic", return_value=100)
            clock = {"boot": 100}
            mock("tacpad.boottime", side_effect=lambda: clock["boot"])
            mock(
                "tacpad.select.select",
                side_effect=[([42], [], [])] * cycles + [KeyboardInterrupt()],
            )
            hardware = with_indicator and not dry_run
            state_count = (cycles + 1) * (2 if hardware else 1)
            states = [tacpad.probe.TouchFrames(5) for _ in range(state_count)]
            if settling_error:
                states[2 if hardware else 1] = TimeoutError("settling failed")
            state_index = 0

            def synchronize(*args):
                nonlocal state_index
                index = state_index
                state_index += 1
                if invalid_settle is not None and index == invalid_settle[0]:
                    clock["boot"] = 186 if invalid_settle[1] == "deadline" else 101
                if isinstance(states[index], BaseException):
                    raise states[index]
                return states[index]

            sync = mock("tacpad.synchronize", side_effect=synchronize)
            if normal_exit:
                tacpad.run(layout(), 85, 0.7, dry_run, with_indicator)
            else:
                with self.assertRaises((KeyboardInterrupt, OSError, ValueError)):
                    tacpad.run(layout(), 85, 0.7, dry_run, with_indicator)
            return ioctl, keyboard, closed, sync, output

    def test_pretransition_frames_are_discarded_and_resources_closed(self):
        ioctl, keyboard, closed, sync, _ = self.mocked_run()
        self.assertEqual(sync.call_count, 4)
        keyboard.return_value.emit.assert_not_called()
        keyboard.return_value.close.assert_called_once()
        self.assertIn((42, tacpad.EVIOCGRAB, 1), [call.args for call in ioctl.call_args_list])
        self.assertIn((42, tacpad.EVIOCGRAB, 0), [call.args for call in ioctl.call_args_list])
        closed.assert_called_once_with(42)

    def test_dry_run_never_creates_keyboard_or_grabs(self):
        ioctl, keyboard, closed, sync, _ = self.mocked_run(dry_run=True)
        keyboard.assert_not_called()
        self.indicator_factory.assert_not_called()
        self.assertNotIn(tacpad.EVIOCGRAB, [call.args[1] for call in ioctl.call_args_list])
        closed.assert_called_once_with(42)

    def test_failed_grab_stops_without_announcing_on(self):
        def ioctl_effect(fd, request, value):
            if request == tacpad.EVIOCGRAB and value == 1:
                raise OSError("busy")

        ioctl, keyboard, closed, sync, output = self.mocked_run(ioctl_effect=ioctl_effect)
        self.assertEqual(sync.call_count, 2)
        self.assertNotIn("ON", [call.args[0] for call in output.call_args_list])
        keyboard.return_value.close.assert_called_once()
        closed.assert_called_once_with(42)

    def test_settling_failure_releases_grab(self):
        ioctl, keyboard, closed, sync, output = self.mocked_run(settling_error=True)
        self.assertIn((42, tacpad.EVIOCGRAB, 0), [call.args for call in ioctl.call_args_list])
        self.assertNotIn("ON", [call.args[0] for call in output.call_args_list])
        self.indicator_factory.return_value.set.assert_called_once_with(False)
        closed.assert_called_once_with(42)

    def test_ungrab_failure_still_closes_devices(self):
        def ioctl_effect(fd, request, value):
            if request == tacpad.EVIOCGRAB and value == 0:
                raise OSError("ungrab failed")

        ioctl, keyboard, closed, sync, _ = self.mocked_run(ioctl_effect=ioctl_effect)
        keyboard.return_value.close.assert_called_once()
        closed.assert_called_once_with(42)

    def test_settling_has_a_deadline(self):
        clock = itertools.count(0, 0.2)
        with (
            patch.object(tacpad, "boottime", side_effect=lambda: next(clock)),
            patch.object(tacpad.time, "monotonic", side_effect=lambda: next(clock)),
            patch.object(tacpad.select, "select", return_value=([], [], [])),
            patch.object(tacpad.probe, "slot_values", return_value=(1, -1, -1, -1, -1)),
            patch.object(tacpad.probe, "evdev_read", return_value=bytes(96)),
        ):
            with self.assertRaises(TimeoutError):
                tacpad.synchronize(42, self.axes(), 100)

    def test_sigterm_uses_an_exception_shutdown(self):
        with self.assertRaises(KeyboardInterrupt):
            tacpad.interrupted(15, None)

    def test_suspend_cancels_instead_of_replaying_gestures(self):
        with (
            patch.object(tacpad, "boottime", return_value=102),
            patch.object(tacpad.time, "monotonic", return_value=100),
        ):
            with self.assertRaisesRegex(OSError, "Suspend"):
                tacpad.check_suspend(0)

    def test_indicator_follows_startup_and_successful_activation(self):
        self.mocked_run()
        self.assertEqual(
            self.indicator_factory.return_value.set.call_args_list,
            [call(False), call(True)],
        )
        self.indicator_factory.return_value.close.assert_called_once()

    def test_indicator_follows_on_and_off_transitions(self):
        ioctl, _, _, sync, _ = self.mocked_run(cycles=2)
        self.assertEqual(sync.call_count, 6)
        self.assertEqual(
            self.indicator_factory.return_value.set.call_args_list,
            [call(False), call(True), call(False)],
        )
        self.assertEqual(
            [c.args[2] for c in ioctl.call_args_list if c.args[1] == tacpad.EVIOCGRAB],
            [1, 0],
        )

    def test_software_only_opt_out_never_opens_indicator(self):
        self.mocked_run(with_indicator=False)
        self.indicator_factory.assert_not_called()

    def test_indicator_validation_failure_closes_keyboard_and_input(self):
        ioctl, keyboard, closed, _, _ = self.mocked_run(
            indicator_open_effect=ValueError("descriptor changed")
        )
        self.assertNotIn(tacpad.EVIOCGRAB, [c.args[1] for c in ioctl.call_args_list])
        keyboard.return_value.close.assert_called_once()
        closed.assert_called_once_with(42)

    def test_indicator_on_failure_does_not_announce_on_and_releases_grab(self):
        ioctl, keyboard, closed, _, output = self.mocked_run(
            indicator_set_effect=[None, OSError("indicator on failed")]
        )
        self.assertIn((42, tacpad.EVIOCGRAB, 0), [c.args for c in ioctl.call_args_list])
        self.assertNotIn("ON", [c.args[0] for c in output.call_args_list])
        self.indicator_factory.return_value.close.assert_called_once()
        keyboard.return_value.close.assert_called_once()
        closed.assert_called_once_with(42)

    def test_indicator_startup_off_failure_never_grabs_touchpad(self):
        ioctl, keyboard, closed, _, _ = self.mocked_run(
            indicator_set_effect=OSError("startup off failed")
        )
        self.assertNotIn(tacpad.EVIOCGRAB, [c.args[1] for c in ioctl.call_args_list])
        self.indicator_factory.return_value.close.assert_called_once()
        keyboard.return_value.close.assert_called_once()
        closed.assert_called_once_with(42)

    def test_indicator_shutdown_failure_still_closes_keyboard_and_input(self):
        ioctl, keyboard, closed, _, output = self.mocked_run(
            indicator_close_effect=OSError("indicator off failed")
        )
        self.assertIn((42, tacpad.EVIOCGRAB, 0), [c.args for c in ioctl.call_args_list])
        keyboard.return_value.close.assert_called_once()
        closed.assert_called_once_with(42)
        self.assertTrue(any("indicator shutdown failed" in c.args[0] for c in output.call_args_list))

    def test_explicit_off_failure_warns_even_when_cleanup_succeeds(self):
        _, keyboard, closed, _, output = self.mocked_run(
            cycles=2,
            indicator_set_effect=[None, None, OSError("explicit off failed")],
        )
        messages = [c.args[0] for c in output.call_args_list]
        self.assertTrue(any("indicator OFF request failed" in line for line in messages))
        self.assertTrue(any("hardware state as uncertain" in line for line in messages))
        self.assertNotIn("OFF", messages)
        self.indicator_factory.return_value.close.assert_called_once()
        keyboard.return_value.close.assert_called_once()
        closed.assert_called_once_with(42)

    def test_synthetic_keys_are_released_before_indicator_cleanup(self):
        self.mocked_run()
        self.assertEqual(
            self.cleanup.mock_calls,
            [call.keyboard(), call.indicator(), call.input(42)],
        )

    def test_ungrab_failure_closes_source_before_hardware_cleanup(self):
        def ioctl_effect(fd, request, value):
            if request == tacpad.EVIOCGRAB and value == 0:
                raise OSError("ungrab failed")

        self.mocked_run(ioctl_effect=ioctl_effect)
        self.assertEqual(
            self.cleanup.mock_calls,
            [call.input(42), call.keyboard(), call.indicator()],
        )

    def test_deadline_during_settling_prevents_indicator_on(self):
        _, _, _, _, output = self.mocked_run(
            invalid_settle=(2, "deadline"), normal_exit=True
        )
        self.indicator_factory.return_value.set.assert_called_once_with(False)
        self.assertNotIn("ON", [c.args[0] for c in output.call_args_list])

    def test_suspend_during_settling_prevents_indicator_on(self):
        _, _, _, _, output = self.mocked_run(invalid_settle=(2, "suspend"))
        self.indicator_factory.return_value.set.assert_called_once_with(False)
        self.assertNotIn("ON", [c.args[0] for c in output.call_args_list])

    def test_invalid_post_write_settling_does_not_announce_on(self):
        for reason in ("deadline", "suspend"):
            with self.subTest(reason=reason):
                _, _, _, _, output = self.mocked_run(
                    invalid_settle=(3, reason), normal_exit=reason == "deadline"
                )
                self.indicator_factory.return_value.close.assert_called_once()
                self.assertNotIn("ON", [c.args[0] for c in output.call_args_list])

    def test_cli_indicator_control_is_opt_in(self):
        for flags, enabled in (([], False), (["--indicator"], True), (["--no-indicator"], False)):
            with (
                self.subTest(flags=flags),
                patch("sys.argv", ["tacpad.py", "--seconds", "85", *flags]),
                patch.object(tacpad, "run") as run,
            ):
                self.assertEqual(tacpad.main(), 0)
                self.assertEqual(run.call_args.args[-1], enabled)

    def test_cli_defaults_to_unbounded_daemon_mode(self):
        with (
            patch("sys.argv", ["tacpad.py", "--indicator"]),
            patch.object(tacpad, "run") as run,
        ):
            self.assertEqual(tacpad.main(), 0)
            self.assertIsNone(run.call_args.args[1])
            self.assertTrue(run.call_args.args[-1])

    def test_unbounded_mode_runs_until_interrupted(self):
        with ExitStack() as stack:
            def mock(target, **kwargs):
                return stack.enter_context(patch(target, **kwargs))

            mock("tacpad.probe.discover", return_value=[{"event": "/dev/input/event9"}])
            mock("tacpad.probe.validate_fd", return_value=self.axes())
            mock("tacpad.os.open", return_value=42)
            closed = mock("tacpad.os.close")
            mock("tacpad.fcntl.flock")
            ioctl = mock("tacpad.fcntl.ioctl")
            keyboard = mock("tacpad.VirtualKeyboard")
            mock("tacpad.hid_indicator.HIDIndicator")
            mock("tacpad.time.monotonic", return_value=100)
            mock("tacpad.boottime", return_value=100)
            mock("tacpad.synchronize", return_value=tacpad.probe.TouchFrames(5))
            mock("tacpad.select.select", side_effect=[([], [], []), KeyboardInterrupt()])
            output = mock("builtins.print")

            with self.assertRaises(KeyboardInterrupt):
                tacpad.run(layout(), seconds=None, hold=0.7, dry_run=False, with_indicator=True)

            self.assertTrue(
                any(
                    "Stop with Ctrl+C." in c.args[0] and "Automatic stop" not in c.args[0]
                    for c in output.call_args_list
                )
            )
            keyboard.return_value.close.assert_called_once()
            closed.assert_called_once_with(42)
            self.assertNotIn(tacpad.EVIOCGRAB, [c.args[1] for c in ioctl.call_args_list])

    def test_each_emission_checks_deadline_and_suspend(self):
        for reason in ("deadline", "suspend"):
            with self.subTest(reason=reason), ExitStack() as stack:
                def mock(target, **kwargs):
                    return stack.enter_context(patch(target, **kwargs))

                state = {"boot": 100}
                mock("tacpad.probe.discover", return_value=[{"event": "/dev/input/event9"}])
                mock("tacpad.probe.validate_fd", return_value=self.axes())
                mock("tacpad.os.open", return_value=42)
                closed = mock("tacpad.os.close")
                mock("tacpad.fcntl.flock")
                mock("tacpad.fcntl.ioctl")
                mock("builtins.print")
                mock("tacpad.time.monotonic", return_value=100)
                mock("tacpad.boottime", side_effect=lambda: state["boot"])
                mock("tacpad.select.select", side_effect=[
                    ([42], [], []), ([42], [], []), KeyboardInterrupt(),
                ])
                mock("tacpad.synchronize", side_effect=[
                    tacpad.probe.TouchFrames(5), tacpad.probe.TouchFrames(5),
                ])
                events = []
                for sec, tracking_id, x in ((102, 2, 295), (103, 3, 1000)):
                    events.extend([
                        (sec, 0, 3, 0x39, tracking_id),
                        (sec, 0, 3, 0x35, x),
                        (sec, 0, 3, 0x36, 533),
                        (sec, 0, 0, 0, 0),
                        (sec, 100000, 3, 0x39, -1),
                        (sec, 100000, 0, 0, 0),
                    ])
                keys = b"".join(tacpad.probe.INPUT_EVENT.pack(*event) for event in events)
                mock("tacpad.os.read", side_effect=[
                    self.events()[:tacpad.probe.INPUT_EVENT.size * 6], keys,
                ])
                keyboard = mock("tacpad.VirtualKeyboard").return_value
                mock("tacpad.hid_indicator.HIDIndicator")

                def emitted(key):
                    state["boot"] = 186 if reason == "deadline" else 101

                keyboard.emit.side_effect = emitted
                if reason == "deadline":
                    tacpad.run(layout(), 85, 0.7, False)
                else:
                    with self.assertRaisesRegex(OSError, "Suspend"):
                        tacpad.run(layout(), 85, 0.7, False)
                keyboard.emit.assert_called_once_with("7")
                keyboard.close.assert_called_once()
                closed.assert_called_once_with(42)


if __name__ == "__main__":
    unittest.main()
