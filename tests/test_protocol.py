"""Protocol/encoding unit tests (no tablet required)."""

import unittest

from tabbridge.protocol import (
    HID_ID_KEYBOARD,
    HID_ID_MOUSE,
    KEYBOARD_REPORT_DESC,
    MAX_CLIPBOARD_TEXT_BYTES,
    MOUSE_REPORT_DESC,
    DeviceMessageStream,
    UhidKeyboard,
    UhidMouse,
    create_devices,
    destroy_devices,
    get_clipboard,
    set_clipboard,
    uhid_create,
    uhid_destroy,
    uhid_input,
)


class ProtocolTests(unittest.TestCase):
    def test_report_descriptors(self):
        self.assertEqual(len(MOUSE_REPORT_DESC), 67)
        self.assertEqual(len(KEYBOARD_REPORT_DESC), 63)
        self.assertEqual(MOUSE_REPORT_DESC[:4], bytes.fromhex("05010902"))
        self.assertEqual(KEYBOARD_REPORT_DESC[:4], bytes.fromhex("05010906"))

    def test_uhid_create_layout(self):
        msg = uhid_create(HID_ID_KEYBOARD, b"\x05\x01", "K")
        self.assertEqual(
            msg,
            bytes([12, 0, 1, 0, 0, 0, 0, 1, ord("K"), 0, 2, 0x05, 0x01]),
        )

    def test_uhid_input_layout(self):
        msg = uhid_input(HID_ID_MOUSE, bytes([1, 2, 3, 4, 5]))
        self.assertEqual(msg, bytes([13, 0, 2, 0, 5, 1, 2, 3, 4, 5]))

    def test_uhid_destroy_layout(self):
        self.assertEqual(uhid_destroy(1), bytes([14, 0, 1]))

    def test_create_destroy_devices(self):
        data = create_devices()
        # Keyboard: id=1, vendor=046d, product=c31c; mouse: id=2, vendor=046d, product=c077.
        self.assertIn(bytes([12, 0, 1, 0x04, 0x6D, 0xC3, 0x1C]), data)
        self.assertIn(bytes([12, 0, 2, 0x04, 0x6D, 0xC0, 0x77]), data)
        self.assertEqual(destroy_devices(), bytes([14, 0, 1, 14, 0, 2]))

    def test_mouse_motion_split_and_buttons(self):
        sent = []
        mouse = UhidMouse(sent.append)
        mouse.update(buttons=1, dx=300, dy=-200)
        reports = [m[5:] for m in sent]
        self.assertGreaterEqual(len(reports), 3)
        self.assertTrue(all(r[0] & 1 for r in reports))
        total_x = sum(r[1] - 256 if r[1] > 127 else r[1] for r in reports)
        total_y = sum(r[2] - 256 if r[2] > 127 else r[2] for r in reports)
        self.assertEqual((total_x, total_y), (300, -200))

    def test_mouse_click_without_motion(self):
        sent = []
        mouse = UhidMouse(sent.append)
        mouse.update(buttons=1)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][5:][0], 1)
        mouse.update(buttons=0)
        self.assertEqual(sent[1][5:][0], 0)

    def test_mouse_scroll_residual(self):
        sent = []
        mouse = UhidMouse(sent.append)
        mouse.update(buttons=0, vscroll=0.5)
        self.assertEqual(sent, [])
        mouse.update(buttons=0, vscroll=0.5)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][5:][3], 1)
        self.assertEqual(sent[0][5:][4], 0)

    def test_keyboard_letter_and_modifier(self):
        sent = []
        kb = UhidKeyboard(sent.append)
        kb.key_event(30, True)   # KEY_A
        kb.key_event(42, True)   # KEY_LEFTSHIFT
        self.assertEqual(sent[0][5:], bytes([0, 0, 4, 0, 0, 0, 0, 0]))
        self.assertEqual(sent[1][5:], bytes([2, 0, 4, 0, 0, 0, 0, 0]))
        kb.key_event(42, False)
        kb.key_event(30, False)
        self.assertEqual(sent[-1][5:], bytes(8))

    def test_keyboard_rollover(self):
        sent = []
        kb = UhidKeyboard(sent.append)
        for code in [30, 48, 46, 32, 18, 33, 35]:  # 7 keys
            kb.key_event(code, True)
        self.assertEqual(sent[-1][5:], bytes([0, 0] + [1] * 6))

    def test_keyboard_release_all(self):
        sent = []
        kb = UhidKeyboard(sent.append)
        kb.release_all()
        self.assertEqual(sent[-1][5:], bytes(8))

    def test_get_clipboard_layout(self):
        self.assertEqual(get_clipboard(), b"\x08\x00")
        self.assertEqual(get_clipboard(1), b"\x08\x01")

    def test_set_clipboard_layout(self):
        msg = set_clipboard("hi", 1, False)
        self.assertEqual(
            msg,
            bytes.fromhex("09") + (1).to_bytes(8, "big") + b"\x00"
            + (2).to_bytes(4, "big") + b"hi",
        )
        self.assertEqual(set_clipboard("hi", 2, True)[9], 1)

    def test_set_clipboard_truncates_on_utf8_boundary(self):
        text = "é" * 200_000  # 2 bytes each, exceeds the limit
        msg = set_clipboard(text, 1, False)
        size = int.from_bytes(msg[10:14], "big")
        self.assertLessEqual(size, MAX_CLIPBOARD_TEXT_BYTES)
        self.assertEqual(size % 2, 0)
        msg[14:].decode("utf-8")

    def test_device_message_stream_partial(self):
        clip = b"hello"
        raw = (
            bytes([0]) + len(clip).to_bytes(4, "big") + clip
            + bytes([1]) + (12345).to_bytes(8, "big")
            + bytes([2]) + (1).to_bytes(2, "big") + (3).to_bytes(2, "big") + b"abc"
        )
        parser = DeviceMessageStream()
        events = []
        for i in range(0, len(raw), 2):
            events.extend(parser.feed(raw[i:i + 2]))
        self.assertEqual(
            events,
            [
                ("clipboard", "hello"),
                ("ack", 12345),
                ("uhid_output", 1, b"abc"),
            ],
        )

    def test_device_message_unknown_type(self):
        parser = DeviceMessageStream()
        with self.assertRaises(ValueError):
            list(parser.feed(bytes([99])))


if __name__ == "__main__":
    unittest.main()
