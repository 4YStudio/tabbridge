"""Daemon state-machine tests with fake evdev devices (no real input grabbed)."""

import errno
import unittest
from unittest import mock

from tabbridge import evdev
from tabbridge.daemon import TabBridge
from tabbridge.keymap import KEY_NAME_TO_CODE


class DummyDevice:
    def __init__(self, path):
        self.path = path
        self.name = path.rsplit("/", 1)[-1]
        self.fd = -1
        self.grabbed = False
        self.closed = False

    def open(self):
        return self

    def grab(self):
        self.grabbed = True

    def ungrab(self):
        self.grabbed = False

    def close(self):
        self.closed = True

    def read_events(self):
        return []


class FakeControl:
    def __init__(self):
        self.sent = []

    def send(self, data):
        self.sent.append(bytes(data))


def make_info(path, name, mouse=False, keyboard=False):
    return evdev.DeviceInfo(
        path=path,
        name=name,
        is_mouse=mouse,
        is_keyboard=keyboard,
        has_rel=mouse,
        has_abs=False,
        key_count=100,
    )


def decode_inputs(sent):
    """Return (id, data) for every UHID_INPUT control message."""
    out = []
    for raw in sent:
        if raw[0] == 13:
            hid_id = int.from_bytes(raw[1:3], "big")
            size = int.from_bytes(raw[3:5], "big")
            out.append((hid_id, raw[5:5 + size]))
    return out


class DaemonTests(unittest.TestCase):
    def setUp(self):
        self.control = FakeControl()
        self.mouse_info = make_info("/dev/input/fake-mouse", "Fake Mouse", mouse=True)
        self.kbd_info = make_info("/dev/input/fake-kbd", "Fake Keyboard", keyboard=True)
        patcher = mock.patch("tabbridge.daemon.evdev.EvdevDevice", DummyDevice)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.bridge = TabBridge(
            control=self.control,
            mouse_infos=[self.mouse_info],
            keyboard_infos=[self.kbd_info],
            log=lambda _line: None,
        )
        self.insert = KEY_NAME_TO_CODE["KEY_INSERT"]
        self.key_a = KEY_NAME_TO_CODE["KEY_A"]
        self.lshift = KEY_NAME_TO_CODE["KEY_LEFTSHIFT"]

    def key(self, code, value):
        self.bridge.handle_key(evdev.Event(evdev.EV_KEY, code, value))

    def mouse(self, ev_type, code, value):
        self.bridge.handle_mouse(evdev.Event(ev_type, code, value))

    def test_toggle_switches_on_release_not_press(self):
        self.key(self.insert, 1)
        self.assertEqual(self.bridge.mode, "host")
        self.assertFalse(any(d.grabbed for d in self.bridge.devices))
        self.key(self.insert, 2)  # repeat ignored
        self.assertEqual(self.bridge.mode, "host")
        self.key(self.insert, 0)
        self.assertEqual(self.bridge.mode, "tablet")
        self.assertTrue(all(d.grabbed for d in self.bridge.devices))

    def test_keyboard_forwarded_in_tablet_mode(self):
        self.key(self.insert, 1)
        self.key(self.insert, 0)
        self.control.sent.clear()
        self.key(self.key_a, 1)
        self.key(self.key_a, 2)  # repeat ignored
        self.key(self.key_a, 0)
        inputs = decode_inputs(self.control.sent)
        self.assertEqual(len(inputs), 2)
        self.assertEqual(inputs[0], (1, bytes([0, 0, 0x04, 0, 0, 0, 0, 0])))
        self.assertEqual(inputs[1], (1, bytes(8)))

    def test_modifiers_in_tablet_mode(self):
        self.bridge.enter_tablet("test")
        self.control.sent.clear()
        self.key(self.lshift, 1)
        self.key(self.key_a, 1)
        self.key(self.key_a, 0)
        self.key(self.lshift, 0)
        inputs = decode_inputs(self.control.sent)
        self.assertEqual(inputs[1], (1, bytes([2, 0, 0x04, 0, 0, 0, 0, 0])))

    def test_toggle_key_not_forwarded_and_returns_on_release(self):
        self.bridge.enter_tablet("test")
        self.control.sent.clear()
        self.key(self.insert, 1)
        self.assertEqual(self.bridge.mode, "tablet")  # still grabbed until release
        self.assertEqual(self.control.sent, [])
        self.key(self.insert, 0)
        self.assertEqual(self.bridge.mode, "host")
        self.assertFalse(any(d.grabbed for d in self.bridge.devices))
        # release_all of both mouse and keyboard -> two zeroed HID reports
        inputs = decode_inputs(self.control.sent)
        self.assertEqual(len(inputs), 2)
        self.assertIn((1, bytes(8)), inputs)
        self.assertIn((2, bytes([0, 0, 0, 0, 0])), inputs)

    def test_mouse_motion_and_buttons(self):
        self.bridge.enter_tablet("test")
        self.control.sent.clear()
        self.mouse(evdev.EV_REL, evdev.REL_X, 10)
        self.mouse(evdev.EV_REL, evdev.REL_Y, -5)
        self.mouse(evdev.EV_KEY, evdev.BTN_LEFT, 1)
        self.mouse(evdev.EV_SYN, evdev.SYN_REPORT, 0)
        inputs = decode_inputs(self.control.sent)
        self.assertEqual(len(inputs), 1)
        hid_id, data = inputs[0]
        self.assertEqual(hid_id, 2)
        self.assertEqual(data[0], 1)   # left button
        self.assertEqual(data[1], 10)
        self.assertEqual(data[2], 251)  # -5 as unsigned byte
        self.control.sent.clear()
        self.mouse(evdev.EV_KEY, evdev.BTN_LEFT, 0)
        self.mouse(evdev.EV_SYN, evdev.SYN_REPORT, 0)
        inputs = decode_inputs(self.control.sent)
        self.assertEqual(inputs[-1][1][0], 0)

    def test_mouse_side_button_toggles_both_ways(self):
        self.bridge.toggle_mouse_codes = {evdev.BTN_SIDE}
        # Host mode: press arms, release enters tablet mode (and grabs).
        self.mouse(evdev.EV_KEY, evdev.BTN_SIDE, 1)
        self.assertEqual(self.bridge.mode, "host")
        self.mouse(evdev.EV_KEY, evdev.BTN_SIDE, 0)
        self.assertEqual(self.bridge.mode, "tablet")
        self.assertTrue(all(d.grabbed for d in self.bridge.devices))
        # The side button itself is never sent to Android.
        self.control.sent.clear()
        self.mouse(evdev.EV_KEY, evdev.BTN_SIDE, 1)
        self.mouse(evdev.EV_SYN, evdev.SYN_REPORT, 0)
        self.assertEqual(self.bridge.mode, "tablet")
        self.assertEqual(decode_inputs(self.control.sent), [])
        # Release leaves tablet mode; only release-all reports are sent.
        self.mouse(evdev.EV_KEY, evdev.BTN_SIDE, 0)
        self.assertEqual(self.bridge.mode, "host")
        self.assertFalse(any(d.grabbed for d in self.bridge.devices))
        inputs = decode_inputs(self.control.sent)
        self.assertTrue(all(data == bytes(len(data)) for _hid, data in inputs))
        self.assertEqual({hid for hid, _ in inputs}, {1, 2})

    def test_other_mouse_buttons_still_forwarded(self):
        self.bridge.toggle_mouse_codes = {evdev.BTN_SIDE}
        self.bridge.enter_tablet("test")
        self.control.sent.clear()
        # BTN_EXTRA (forward button) is not the toggle -> bit 4 in HID report.
        self.mouse(evdev.EV_KEY, evdev.BTN_EXTRA, 1)
        self.mouse(evdev.EV_SYN, evdev.SYN_REPORT, 0)
        inputs = decode_inputs(self.control.sent)
        self.assertEqual(len(inputs), 1)
        self.assertEqual(inputs[0][0], 2)
        self.assertEqual(inputs[0][1][0], 1 << 4)

    def test_mouse_coalescing_merges_until_flush(self):
        self.bridge.enter_tablet("test")
        self.bridge.mouse_hz = 125.0
        self.bridge._mouse_interval = 0.008
        self.bridge._coalesce_active = True
        self.bridge._reset_mouse_motion()
        self.control.sent.clear()
        self.mouse(evdev.EV_REL, evdev.REL_X, 4)
        self.mouse(evdev.EV_REL, evdev.REL_Y, 3)
        self.mouse(evdev.EV_SYN, evdev.SYN_REPORT, 0)
        self.mouse(evdev.EV_REL, evdev.REL_X, 6)
        self.mouse(evdev.EV_SYN, evdev.SYN_REPORT, 0)
        self.assertEqual(decode_inputs(self.control.sent), [])
        self.bridge._flush_mouse()
        inputs = decode_inputs(self.control.sent)
        self.assertEqual(len(inputs), 1)
        self.assertEqual(inputs[0][1][1], 10)
        self.assertEqual(inputs[0][1][2], 3)

    def test_button_flushes_immediately_with_coalescing(self):
        self.bridge.enter_tablet("test")
        self.bridge._coalesce_active = True
        self.bridge._reset_mouse_motion()
        self.control.sent.clear()
        self.mouse(evdev.EV_KEY, evdev.BTN_LEFT, 1)
        self.mouse(evdev.EV_SYN, evdev.SYN_REPORT, 0)
        inputs = decode_inputs(self.control.sent)
        self.assertEqual(len(inputs), 1)
        self.assertEqual(inputs[0][1][0], 1)

    def test_check_connection_detects_dead_socket(self):
        class LostControl(FakeControl):
            def check_alive(self):
                return OSError(errno.EPIPE, "gone")
        self.bridge.control = LostControl()
        self.assertTrue(self.bridge._check_connection() is False)
        self.assertIsNotNone(self.bridge.connection_lost)

    def test_mouse_toggle_can_be_disabled(self):
        self.bridge.toggle_mouse_codes = set()
        self.mouse(evdev.EV_KEY, evdev.BTN_SIDE, 1)
        self.mouse(evdev.EV_KEY, evdev.BTN_SIDE, 0)
        self.assertEqual(self.bridge.mode, "host")

    def test_async_hotplug_worker_integrates_device(self):
        self.bridge.auto_discover = True
        self.bridge.enter_tablet("test")
        self.bridge._ensure_workers()
        new_path = "/dev/input/fake-kbd-async"
        info = make_info(new_path, "Async Keyboard", keyboard=True)
        dev = DummyDevice(new_path)
        self.bridge._pending_paths[new_path] = [None, 0]
        with mock.patch.object(evdev, "open_inspected", return_value=(info, dev)):
            self.bridge._hotplug_paths.put(new_path)
            item = self.bridge._hotplug_ready.get(timeout=2.0)
        self.assertEqual(item[0], new_path)
        self.assertEqual(item[1], dev)
        self.assertTrue(item[3])  # keyboard
        self.bridge._hotplug_ready.put(item)
        self.bridge._integrate_hotplug()
        self.assertIn(dev, self.bridge.devices)
        self.assertTrue(dev.grabbed)
        self.assertNotIn(new_path, self.bridge._pending_paths)
        self.assertIn(new_path, self.bridge._known_paths)
        self.bridge._drop_device(dev)
        self.assertNotIn(dev, self.bridge.devices)
        self.bridge._closer_queue.put(None)

    def test_async_hotplug_retries_when_open_fails(self):
        self.bridge.auto_discover = True
        self.bridge._ensure_workers()
        path = "/dev/input/fake-race"
        self.bridge._pending_paths[path] = [None, 0]
        with mock.patch.object(evdev, "open_inspected", return_value=None):
            self.bridge._hotplug_paths.put(path)
            item = self.bridge._hotplug_ready.get(timeout=2.0)
        self.assertEqual(item, (path, None, False, False))
        self.bridge._hotplug_ready.put(item)
        self.bridge._integrate_hotplug()
        # Failed open must NOT be treated as a permanent ignore: schedule retry.
        self.assertIn(path, self.bridge._pending_paths)
        self.assertNotIn(path, self.bridge._known_paths)
        due, attempts = self.bridge._pending_paths[path]
        self.assertEqual(attempts, 1)
        self.assertIsNotNone(due)
        # After the delay, _retry_pending re-queues the path.
        self.bridge._pending_paths[path][0] = 0.0
        self.bridge._hotplug_paths = mock.MagicMock()
        self.bridge._retry_pending()
        self.bridge._hotplug_paths.put.assert_called_once_with(path)
        self.assertIsNone(self.bridge._pending_paths[path][0])
        self.bridge._closer_queue.put(None)

    def test_hotplug_adds_and_grabs_new_keyboard_in_tablet_mode(self):
        self.bridge.auto_discover = True
        self.bridge._known_paths = {self.mouse_info.path, self.kbd_info.path}
        self.bridge.enter_tablet("test")
        new_info = make_info("/dev/input/fake-kbd2", "New Keyboard", keyboard=True)
        infos = {i.path: i for i in (self.mouse_info, self.kbd_info, new_info)}
        with mock.patch.object(
            evdev, "input_paths", return_value=list(infos)
        ), mock.patch.object(
            evdev, "inspect_device", side_effect=lambda p: infos.get(p)
        ) as inspect:
            self.bridge._refresh_devices()
        # Existing open devices are not re-opened/re-classified.
        inspect.assert_called_once_with("/dev/input/fake-kbd2")
        by_path = {d.path: d for d in self.bridge.devices}
        self.assertIn("/dev/input/fake-kbd2", by_path)
        self.assertTrue(by_path["/dev/input/fake-kbd2"].grabbed)
        # Unplugging it again drops it cleanly.
        with mock.patch.object(
            evdev, "input_paths", return_value=[self.mouse_info.path, self.kbd_info.path]
        ), mock.patch.object(evdev, "inspect_device") as inspect2:
            self.bridge._refresh_devices()
        inspect2.assert_not_called()
        self.assertNotIn("/dev/input/fake-kbd2",
                         {d.path for d in self.bridge.devices})

    def test_hotplug_does_not_reinspect_existing_ignored_devices(self):
        self.bridge.auto_discover = True
        self.bridge._known_paths = {
            self.mouse_info.path,
            self.kbd_info.path,
            "/dev/input/fake-audio",
        }
        with mock.patch.object(
            evdev,
            "input_paths",
            return_value=[
                self.mouse_info.path,
                self.kbd_info.path,
                "/dev/input/fake-audio",
            ],
        ), mock.patch.object(evdev, "inspect_device") as inspect:
            for _ in range(3):
                self.bridge._refresh_devices()
        inspect.assert_not_called()

    def test_connection_loss_returns_devices_without_sending(self):
        self.bridge.enter_tablet("test")
        self.control.sent.clear()
        self.bridge.note_connection_lost(BrokenPipeError(32, "Broken pipe"))
        self.assertEqual(self.bridge.mode, "host")
        self.assertFalse(any(d.grabbed for d in self.bridge.devices))
        self.assertEqual(self.control.sent, [])
        self.assertIsInstance(self.bridge.connection_lost, BrokenPipeError)

    def test_edge_crossing_enters_tablet_and_has_cooldown(self):
        class FakeEdge:
            side = "right"
            monitor = type("M", (), {"name": "TEST"})()

            def crossed(self, dx, dy):
                return True

        self.bridge.edge = FakeEdge()
        self.mouse(evdev.EV_REL, evdev.REL_X, 5)
        self.assertEqual(self.bridge.mode, "tablet")
        # Leave via toggle; the 1 s cooldown must block an immediate retrigger.
        self.key(self.insert, 1)
        self.key(self.insert, 0)
        self.assertEqual(self.bridge.mode, "host")
        self.mouse(evdev.EV_REL, evdev.REL_X, 5)
        self.assertEqual(self.bridge.mode, "host")


if __name__ == "__main__":
    unittest.main()
