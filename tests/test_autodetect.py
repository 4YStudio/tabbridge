"""Auto-detection helpers: state, remembered devices, probing, serial choice."""

import os
import unittest
from unittest import mock

from tabbridge import adb, evdev, inputs, state


def info(path, name, mouse=False, keyboard=False):
    return evdev.DeviceInfo(
        path=path,
        name=name,
        is_mouse=mouse,
        is_keyboard=keyboard,
        has_rel=mouse,
        has_abs=False,
        key_count=100,
    )


MOUSE_A = info("/dev/input/event1", "Mouse A", mouse=True)
MOUSE_B = info("/dev/input/event2", "Mouse B", mouse=True)
KBD_A = info("/dev/input/event3", "Keyboard A", keyboard=True)
KBD_B = info("/dev/input/event4", "Keyboard B", keyboard=True)
INFOS = [MOUSE_A, MOUSE_B, KBD_A, KBD_B]

RUST_MOUSE = info("/dev/input/event30", "mouce-library-fake-mouse", mouse=True)
RUST_KBD = info("/dev/input/event29", "RustDesk UInput Keyboard", keyboard=True)
YDOTOOL = info("/dev/input/event28", "ydotoold virtual device",
                mouse=True, keyboard=True)


class InputSelectionTests(unittest.TestCase):
    def test_auto_includes_all_devices_even_with_saved_names(self):
        # A stale remembered device must not hide the keyboard actually in use.
        state_dict = {"mouse_names": ["Mouse B"], "keyboard_names": ["Keyboard A"]}
        mice, kbs = inputs.select_input_devices(
            INFOS, state_dict, probe_seconds=2.0, log=lambda _: None
        )
        self.assertEqual({d.path for d in mice}, {MOUSE_A.path, MOUSE_B.path})
        self.assertEqual({d.path for d in kbs}, {KBD_A.path, KBD_B.path})

    def test_auto_skips_virtual_but_keeps_remote_inputs(self):
        infos = INFOS + [RUST_MOUSE, RUST_KBD, YDOTOOL]
        mice, kbs = inputs.select_input_devices(
            infos, {}, log=lambda _: None
        )
        self.assertEqual(
            {d.path for d in mice},
            {MOUSE_A.path, MOUSE_B.path, RUST_MOUSE.path},
        )
        self.assertEqual(
            {d.path for d in kbs},
            {KBD_A.path, KBD_B.path, RUST_KBD.path},
        )
        self.assertNotIn(YDOTOOL.path, {d.path for d in mice + kbs})

    def test_explicit_args_override_auto_selection(self):
        state_dict = {"mouse_names": ["Mouse B"], "keyboard_names": ["Keyboard B"]}
        mice, kbs = inputs.select_input_devices(
            INFOS, state_dict, mouse_args=["Mouse A"], keyboard_args=["Keyboard A"],
            log=lambda _: None,
        )
        self.assertEqual([d.name for d in mice], ["Mouse A"])
        self.assertEqual([d.name for d in kbs], ["Keyboard A"])

    def test_single_candidate_selected(self):
        infos = [MOUSE_A, KBD_A]
        mice, kbs = inputs.select_input_devices(
            infos, {}, log=lambda _: None
        )
        self.assertEqual([d.path for d in mice], [MOUSE_A.path])
        self.assertEqual([d.path for d in kbs], [KBD_A.path])


class RemoteInputTests(unittest.TestCase):
    def test_remote_markers(self):
        infos = INFOS + [RUST_MOUSE, RUST_KBD, YDOTOOL]
        self.assertEqual([d.name for d in evdev.remote_input_candidates(infos, "mouse")],
                         ["mouce-library-fake-mouse"])
        self.assertEqual([d.name for d in evdev.remote_input_candidates(infos, "keyboard")],
                         ["RustDesk UInput Keyboard"])

    def test_auto_includes_remote_alongside_all_physical(self):
        infos = INFOS + [RUST_MOUSE, RUST_KBD, YDOTOOL]
        state_dict = {"mouse_names": ["Mouse B"], "keyboard_names": ["Keyboard A"]}
        mice, kbs = inputs.select_input_devices(
            infos, state_dict, probe_seconds=2.0, log=lambda _: None
        )
        self.assertEqual(
            {d.name for d in mice},
            {"Mouse A", "Mouse B", "mouce-library-fake-mouse"},
        )
        self.assertEqual(
            {d.name for d in kbs},
            {"Keyboard A", "Keyboard B", "RustDesk UInput Keyboard"},
        )

    def test_explicit_selection_also_includes_remote(self):
        infos = INFOS + [RUST_MOUSE, RUST_KBD]
        mice, kbs = inputs.select_input_devices(
            infos, {}, mouse_args=["Mouse A"], keyboard_args=["Keyboard B"],
            probe_seconds=0.0, log=lambda _: None,
        )
        self.assertEqual({d.name for d in mice}, {"Mouse A", "mouce-library-fake-mouse"})
        self.assertEqual({d.name for d in kbs}, {"Keyboard B", "RustDesk UInput Keyboard"})


class StateTests(unittest.TestCase):
    def test_save_load_roundtrip(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
                self.assertEqual(state.load_state(), {})
                state.save_state({"serial": "abc", "mouse_names": ["M"]})
                self.assertEqual(
                    state.load_state(),
                    {"serial": "abc", "mouse_names": ["M"]},
                )


class SerialTests(unittest.TestCase):
    def test_single_device_auto(self):
        with mock.patch.object(adb, "list_adb_devices", return_value=["ONLY"]):
            self.assertEqual(adb.pick_serial("/bin/adb"), "ONLY")

    def test_remembered_serial_chosen_from_many(self):
        with mock.patch.object(adb, "list_adb_devices", return_value=["A", "B"]):
            self.assertEqual(adb.pick_serial("/bin/adb", preferred="B"), "B")

    def test_many_without_preference_errors(self):
        with mock.patch.object(adb, "list_adb_devices", return_value=["A", "B"]):
            with self.assertRaises(RuntimeError):
                adb.pick_serial("/bin/adb")

    def test_explicit_serial(self):
        with mock.patch.object(adb, "list_adb_devices", return_value=["A", "B"]):
            self.assertEqual(adb.pick_serial("/bin/adb", "A", preferred="B"), "A")

    def test_auto_keyword(self):
        with mock.patch.object(adb, "list_adb_devices", return_value=["ONLY"]):
            self.assertEqual(adb.pick_serial("/bin/adb", "auto", preferred="X"), "ONLY")


if __name__ == "__main__":
    unittest.main()
