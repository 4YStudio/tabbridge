"""Interactive startup wizard helpers (pure profile logic + menu prompts)."""

import os
import tempfile
import unittest
from unittest import mock

from tabbridge import cli, state as state_mod


class WizardTests(unittest.TestCase):
    def test_normalize_defaults_and_invalid(self):
        p = cli._normalize_profile(None)
        self.assertTrue(p["audio"] and p["mount"] and p["clipboard"])
        self.assertEqual(p["toggle_mouse_button"], "forward")
        self.assertEqual(p["toggle_key"], "KEY_INSERT")
        p = cli._normalize_profile(
            {
                "toggle_mouse_button": "bad",
                "toggle_key": "NOT_A_KEY",
                "audio_latency_ms": 5,
                "mouse_scale": "bad",
                "mouse_hz": "bad",
                "edge_monitor": "",
            }
        )
        self.assertEqual(p["toggle_mouse_button"], "forward")
        self.assertEqual(p["toggle_key"], "KEY_INSERT")
        self.assertEqual(p["audio_latency_ms"], 20)
        self.assertEqual(p["mouse_scale"], 1.0)
        self.assertEqual(p["mouse_hz"], 125.0)
        self.assertIsNone(p["edge_monitor"])
        self.assertEqual(cli._normalize_profile({"mouse_hz": 5000})["mouse_hz"], 1000.0)
        self.assertEqual(cli._normalize_profile({"mouse_hz": 0})["mouse_hz"], 0.0)

    def test_profile_summary(self):
        p = cli._normalize_profile(
            {"audio": True, "mount": True, "edge_monitor": "HDMI-A-1",
             "edge_side": "left"}
        )
        text = cli._profile_summary(p)
        self.assertIn("剪贴板：开", text)
        self.assertIn("音频：开", text)
        self.assertIn("存储挂载", text)
        self.assertIn("鼠标前进侧键", text)
        self.assertIn("HDMI-A-1 左边缘", text)

    def test_choose_retries_then_accepts(self):
        with mock.patch.object(cli, "_prompt", side_effect=["bad", "0", "2"]), \
             mock.patch.object(cli, "print"):
            self.assertEqual(cli._choose("title", ["a", "b"], default=1), 2)

    def test_choose_enter_uses_default(self):
        with mock.patch.object(cli, "_prompt", return_value="1"), \
             mock.patch.object(cli, "print"):
            self.assertEqual(cli._choose("title", ["a", "b"], default=2), 1)

    def test_profile_preset_light(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_STATE_HOME": tmp}), \
                 mock.patch("builtins.input", return_value="4"), \
                 mock.patch.object(cli, "print"):
                st = {}
                p = cli._wizard_profile(st)
                saved = state_mod.load_state()
            self.assertFalse(p["audio"])
            self.assertFalse(p["mount"])
            self.assertTrue(p["clipboard"])
            self.assertIn("wizard_profile", st)
            self.assertEqual(saved["wizard_profile"]["audio"], False)

    def test_profile_last_used_is_default(self):
        last = cli._normalize_profile({"audio": False, "mount": False})
        saved_state = {"wizard_profile": last}
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_STATE_HOME": tmp}), \
                 mock.patch("builtins.input", return_value=""), \
                 mock.patch.object(cli, "print"):
                st = dict(saved_state)
                p = cli._wizard_profile(st)
        self.assertFalse(p["audio"])
        self.assertFalse(p["mount"])


if __name__ == "__main__":
    unittest.main()
