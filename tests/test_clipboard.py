"""Clipboard sync state-machine tests with a fake backend/control."""

import unittest

from tabbridge.clipboard import (
    ClipboardSync,
    choose_text_type,
    is_safe_plain_text,
)


class FakeBackend:
    name = "fake"

    def __init__(self, current=None):
        self.current = current
        self.sets = []

    def get(self):
        return self.current

    def set(self, text):
        self.sets.append(text)
        self.current = text
        return True


class FakeControl:
    def __init__(self):
        self.clips = []

    def set_device_clipboard(self, text, paste=False):
        self.clips.append(text)
        return len(self.clips)


class ClipboardSyncTests(unittest.TestCase):
    def setUp(self):
        self.backend = FakeBackend("PC0")
        self.control = FakeControl()
        self.sync = ClipboardSync(
            self.control, self.backend, log=lambda _line: None, interval=10.0
        )

    def test_poll_sends_only_changes(self):
        self.sync.poll_once()
        self.assertEqual(self.control.clips, ["PC0"])
        self.sync.poll_once()
        self.assertEqual(self.control.clips, ["PC0"])
        self.backend.current = "PC1"
        self.sync.poll_once()
        self.assertEqual(self.control.clips, ["PC0", "PC1"])

    def test_device_clipboard_sets_pc_without_bounce(self):
        self.sync.poll_once()  # learn PC0
        self.sync.on_device_clipboard("ANDROID")
        self.assertEqual(self.backend.sets, ["ANDROID"])
        self.sync.poll_once()  # PC clipboard is ANDROID now: no bounce
        self.assertEqual(self.control.clips, ["PC0"])
        # A later PC copy of the same text seen from Android must still sync.
        self.backend.current = "PC2"
        self.sync.poll_once()
        self.assertEqual(self.control.clips, ["PC0", "PC2"])

    def test_echo_from_device_is_ignored(self):
        self.sync.poll_once()
        self.backend.current = "PC1"
        self.sync.poll_once()
        self.assertEqual(self.control.clips, ["PC0", "PC1"])
        # Android echoes the clipboard we just set.
        self.sync.on_device_clipboard("PC1")
        self.assertEqual(self.backend.sets, [])

    def test_device_clipboard_same_as_pc_ignored(self):
        self.sync.poll_once()
        self.sync.on_device_clipboard("PC0")
        self.assertEqual(self.backend.sets, [])

    def test_initial_sync_sends_current_pc_clipboard(self):
        backend = FakeBackend("INIT")
        control = FakeControl()
        sync = ClipboardSync(control, backend, log=lambda _line: None, interval=10.0)
        sync.start()
        try:
            self.assertEqual(control.clips, ["INIT"])
        finally:
            sync.stop()

    def test_empty_clipboard_is_ignored(self):
        self.backend.current = ""
        self.sync.poll_once()
        self.assertEqual(self.control.clips, [])
        self.backend.current = None
        self.sync.poll_once()
        self.assertEqual(self.control.clips, [])

    def test_choose_text_type_refuses_file_clipboards(self):
        self.assertEqual(
            choose_text_type(["text/plain;charset=utf-8", "text/plain"]),
            "text/plain;charset=utf-8",
        )
        self.assertIsNone(
            choose_text_type(["text/uri-list", "text/plain;charset=utf-8"])
        )
        self.assertIsNone(
            choose_text_type(["x-special/gnome-copied-files", "text/plain"])
        )
        self.assertIsNone(choose_text_type(["image/png"]))
        self.assertIsNone(choose_text_type([]))

    def test_uri_list_text_is_rejected(self):
        self.assertFalse(is_safe_plain_text("file:///tmp/a\nfile:///tmp/b"))
        self.assertFalse(is_safe_plain_text("x-special/nautilus-clipboard\ncopy"))
        self.assertTrue(is_safe_plain_text("normal text\nwith lines"))
        self.assertTrue(is_safe_plain_text("see file:///tmp/a"))


if __name__ == "__main__":
    unittest.main()
