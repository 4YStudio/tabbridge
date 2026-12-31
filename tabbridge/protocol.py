"""scrcpy control protocol + UHID mouse/keyboard reports.

This module contains only the small subset of scrcpy's control protocol that
TabBridge needs: creating UHID input devices and sending raw HID reports.
The protocol layout and the HID report descriptors are derived from scrcpy
(Apache-2.0, https://github.com/Genymobile/scrcpy).

Reference files in scrcpy:
  app/src/control_msg.c, app/src/control_msg.h
  app/src/hid/hid_mouse.c, app/src/hid/hid_keyboard.c
  server/.../control/ControlMessageReader.java
"""

from __future__ import annotations

import struct
from typing import Callable, Iterable

from .keymap import HID_USAGE, MAX_KEY_USAGE, MODIFIER_BY_CODE

# scrcpy control message types (ControlMessage.java)
TYPE_GET_CLIPBOARD = 8
TYPE_SET_CLIPBOARD = 9
TYPE_UHID_CREATE = 12
TYPE_UHID_INPUT = 13
TYPE_UHID_DESTROY = 14

# server -> client device message types (DeviceMessage.java)
DEVICE_TYPE_CLIPBOARD = 0
DEVICE_TYPE_ACK_CLIPBOARD = 1
DEVICE_TYPE_UHID_OUTPUT = 2

# ControlMessageReader.CLIPBOARD_TEXT_MAX_LENGTH = (1 << 18) - 14
MAX_CLIPBOARD_TEXT_BYTES = (1 << 18) - 14

# HID device ids used by scrcpy (hid_keyboard.h / hid_mouse.h)
HID_ID_KEYBOARD = 1
HID_ID_MOUSE = 2

# Report descriptors copied verbatim from scrcpy's C sources.
MOUSE_REPORT_DESC = bytes.fromhex(
    "05010902a1010901a1000509190129051500250195057501810295017503810105"
    "010930093109381581257f750895038106050c0a38021581257f750895018106c0c0"
)
KEYBOARD_REPORT_DESC = bytes.fromhex(
    "05010906a101050719e029e7150025017501950881027508950181010508190129"
    "0575019505910275039501910105071900296515002565750895068100c0"
)

# Mouse report: [buttons, dx, dy, wheel, horizontal wheel] (all int8-ish)
MOUSE_REPORT_SIZE = 5
# Keyboard report: [modifiers, reserved, key1..key6]
KEYBOARD_REPORT_SIZE = 8

_U16 = struct.Struct(">H")


def _u16(value: int) -> bytes:
    return _U16.pack(value & 0xFFFF)


def _string_tiny(text: str) -> bytes:
    """scrcpy's 1-byte-length string (write_string_tiny)."""
    raw = text.encode("utf-8")[:127]
    return bytes([len(raw)]) + raw


def uhid_create(
    hid_id: int,
    report_desc: bytes,
    name: str = "",
    vendor_id: int = 0,
    product_id: int = 0,
) -> bytes:
    """Serialize a TYPE_UHID_CREATE control message.

    Layout (big endian):
      type:u8 id:u16 vendor:u16 product:u16 name_len:u8 name
      report_desc_len:u16 report_desc
    """
    if len(report_desc) > 0xFFFF:
        raise ValueError("HID 报告描述符过大")
    return (
        bytes([TYPE_UHID_CREATE])
        + _u16(hid_id)
        + _u16(vendor_id)
        + _u16(product_id)
        + _string_tiny(name)
        + _u16(len(report_desc))
        + report_desc
    )


def uhid_input(hid_id: int, data: bytes) -> bytes:
    """Serialize a TYPE_UHID_INPUT control message."""
    if len(data) > 0xFFFF:
        raise ValueError("HID 报告过大")
    return (
        bytes([TYPE_UHID_INPUT])
        + _u16(hid_id)
        + _u16(len(data))
        + bytes(data)
    )


def uhid_destroy(hid_id: int) -> bytes:
    """Serialize a TYPE_UHID_DESTROY control message."""
    return bytes([TYPE_UHID_DESTROY]) + _u16(hid_id)


def _utf8_truncate(text: str, max_bytes: int) -> bytes:
    """UTF-8 bytes of text, cut on a character boundary at max_bytes."""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return raw
    return raw[:max_bytes].decode("utf-8", "ignore").encode("utf-8")


def get_clipboard(copy_key: int = 0) -> bytes:
    """Serialize TYPE_GET_CLIPBOARD (copy_key: 0 none, 1 copy, 2 cut)."""
    return bytes([TYPE_GET_CLIPBOARD, copy_key & 0xFF])


def set_clipboard(text: str, sequence: int, paste: bool = False) -> bytes:
    """Serialize TYPE_SET_CLIPBOARD (PC -> Android clipboard).

    Layout (big endian):
      type:u8 sequence:u64 paste:u8 length:u32 text:utf8
    """
    raw = _utf8_truncate(text, MAX_CLIPBOARD_TEXT_BYTES)
    return (
        bytes([TYPE_SET_CLIPBOARD])
        + struct.pack(">Q", sequence & 0xFFFFFFFFFFFFFFFF)
        + bytes([1 if paste else 0])
        + struct.pack(">I", len(raw))
        + raw
    )


def create_devices() -> bytes:
    """Control messages creating the TabBridge keyboard and mouse.

    Vendor/product IDs are generic Logitech USB HID IDs (with no matching
    device-specific keylayout on Android), while the patched scrcpy server
    registers both devices on BUS_USB so Android marks them EXTERNAL.
    """
    return (
        uhid_create(
            HID_ID_KEYBOARD,
            KEYBOARD_REPORT_DESC,
            "TabBridge Keyboard",
            vendor_id=0x046D,
            product_id=0xC31C,
        )
        + uhid_create(
            HID_ID_MOUSE,
            MOUSE_REPORT_DESC,
            "TabBridge Mouse",
            vendor_id=0x046D,
            product_id=0xC077,
        )
    )


def destroy_devices() -> bytes:
    return uhid_destroy(HID_ID_KEYBOARD) + uhid_destroy(HID_ID_MOUSE)


SendFn = Callable[[bytes], None]


def _clamp(value: int, low: int, high: int) -> int:
    return low if value < low else high if value > high else value


class UhidMouse:
    """Stateful HID mouse that emits reports through ``send``.

    Follows scrcpy's hid_mouse.c: relative motion is clamped to [-127, 127],
    scroll accumulates fractional values and is truncated towards zero.
    """

    def __init__(self, send: SendFn) -> None:
        self._send = send
        self.buttons = 0
        self._residual_hscroll = 0.0
        self._residual_vscroll = 0.0

    @staticmethod
    def _report(buttons: int, dx: int, dy: int, wheel: int = 0, hwheel: int = 0) -> bytes:
        return bytes(
            (
                buttons & 0x1F,
                _clamp(dx, -127, 127) & 0xFF,
                _clamp(dy, -127, 127) & 0xFF,
                _clamp(wheel, -127, 127) & 0xFF,
                _clamp(hwheel, -127, 127) & 0xFF,
            )
        )

    def _emit(self, dx: int = 0, dy: int = 0, wheel: int = 0, hwheel: int = 0) -> None:
        self._send(uhid_input(HID_ID_MOUSE, self._report(self.buttons, dx, dy, wheel, hwheel)))

    def set_buttons(self, buttons: int) -> None:
        if buttons != self.buttons:
            self.buttons = buttons & 0x1F
            self._emit()

    def move(self, dx: int, dy: int) -> None:
        """Send relative motion, splitting large deltas like scrcpy does."""
        while dx or dy:
            step_x = _clamp(dx, -127, 127)
            step_y = _clamp(dy, -127, 127)
            self._emit(step_x, step_y)
            dx -= step_x
            dy -= step_y

    def scroll(self, vertical: int, horizontal: int = 0) -> None:
        self._residual_vscroll += vertical
        self._residual_hscroll += horizontal
        v = _clamp(int(self._residual_vscroll), -127, 127)
        h = _clamp(int(self._residual_hscroll), -127, 127)
        if not v and not h:
            return
        self._residual_vscroll -= v
        self._residual_hscroll -= h
        self._emit(wheel=v, hwheel=h)

    def update(
        self,
        buttons: int,
        dx: int = 0,
        dy: int = 0,
        vscroll: float = 0.0,
        hscroll: float = 0.0,
    ) -> None:
        """Apply one evdev SYN_REPORT batch and emit HID report(s)."""
        buttons &= 0x1F
        changed = buttons != self.buttons
        self.buttons = buttons

        self._residual_vscroll += vscroll
        self._residual_hscroll += hscroll
        v = _clamp(int(self._residual_vscroll), -127, 127)
        h = _clamp(int(self._residual_hscroll), -127, 127)
        self._residual_vscroll -= v
        self._residual_hscroll -= h

        emitted = False
        while dx or dy:
            step_x = _clamp(dx, -127, 127)
            step_y = _clamp(dy, -127, 127)
            # Attach the wheel to the first motion report of the batch.
            self._emit(step_x, step_y, v if not emitted else 0, h if not emitted else 0)
            emitted = True
            dx -= step_x
            dy -= step_y
        if not emitted and (v or h or changed):
            self._emit(0, 0, v, h)

    def release_all(self) -> None:
        if self.buttons:
            self.buttons = 0
            self._emit()
        else:
            self._emit()


class DeviceMessageStream:
    """Incremental parser for scrcpy server -> client device messages.

    Message layouts (from app/src/device_msg.c):
      CLIPBOARD (0):  type:u8 length:u32 text:utf8
      ACK_CLIPBOARD (1): type:u8 sequence:u64
      UHID_OUTPUT (2): type:u8 id:u16 size:u16 data
    """

    MAX_BUFFER = (1 << 18) + 16

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes):
        """Add bytes and yield decoded messages as tuples.

        ('clipboard', text) | ('ack', sequence) | ('uhid_output', id, data)
        Raises ValueError on an unknown message type or malformed length.
        """
        self._buf.extend(data)
        while self._buf:
            mtype = self._buf[0]
            if mtype == DEVICE_TYPE_CLIPBOARD:
                if len(self._buf) < 5:
                    break
                size = int.from_bytes(self._buf[1:5], "big")
                if size > (1 << 18) - 5:
                    raise ValueError(f"剪贴板消息过大：{size}")
                total = 5 + size
                if len(self._buf) < total:
                    break
                raw = bytes(self._buf[5:total])
                del self._buf[:total]
                yield ("clipboard", raw.decode("utf-8", "replace"))
            elif mtype == DEVICE_TYPE_ACK_CLIPBOARD:
                if len(self._buf) < 9:
                    break
                seq = int.from_bytes(self._buf[1:9], "big")
                del self._buf[:9]
                yield ("ack", seq)
            elif mtype == DEVICE_TYPE_UHID_OUTPUT:
                if len(self._buf) < 5:
                    break
                hid_id = int.from_bytes(self._buf[1:3], "big")
                size = int.from_bytes(self._buf[3:5], "big")
                total = 5 + size
                if len(self._buf) < total:
                    break
                payload = bytes(self._buf[5:total])
                del self._buf[:total]
                yield ("uhid_output", hid_id, payload)
            else:
                raise ValueError(f"未知设备消息类型：{mtype}")
            if len(self._buf) > self.MAX_BUFFER:
                raise ValueError("设备消息缓冲区过大")


class UhidKeyboard:
    """Stateful HID keyboard: 8-byte reports with 6-key rollover."""

    def __init__(self, send: SendFn) -> None:
        self._send = send
        self.mods = 0
        self.keys: set[int] = set()

    def _emit(self) -> None:
        keys = sorted(k for k in self.keys if 0 <= k <= MAX_KEY_USAGE)
        if len(keys) > 6:
            keys = [0x01] * 6  # USB HID ErrorRollOver
        report = bytes([self.mods & 0xFF, 0]) + bytes(keys + [0] * (6 - len(keys)))
        self._send(uhid_input(HID_ID_KEYBOARD, report))

    def key_event(self, linux_code: int, down: bool) -> bool:
        """Update state for a Linux evdev keycode. Returns True if reported."""
        mod_bit = MODIFIER_BY_CODE.get(linux_code)
        if mod_bit is not None:
            if down:
                self.mods |= mod_bit
            else:
                self.mods &= ~mod_bit
            self._emit()
            return True

        usage = HID_USAGE.get(linux_code)
        if usage is None or usage > MAX_KEY_USAGE:
            return False
        if down:
            self.keys.add(usage)
        else:
            self.keys.discard(usage)
        self._emit()
        return True

    def release_all(self) -> None:
        self.mods = 0
        self.keys.clear()
        self._emit()

    def press_keys(self, linux_codes: Iterable[int]) -> None:
        """Utility for tests/selftest: send a report for pressed codes."""
        for code in linux_codes:
            self.key_event(code, True)
        for code in reversed(list(linux_codes)):
            self.key_event(code, False)
