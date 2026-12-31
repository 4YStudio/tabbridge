"""Minimal pure-Python Linux evdev reader (no external dependencies).

Only what TabBridge needs: enumerate input devices, query a few capabilities,
read events from /dev/input/event*, and grab/release a device with EVIOCGRAB.

The ioctl numbers are the standard Linux ones from <linux/input.h>:
  EVIOCGNAME(len)  = _IOC(_IOC_READ, 'E', 0x06, len)
  EVIOCGBIT(ev,n)  = _IOC(_IOC_READ, 'E', 0x20 + ev, n)
  EVIOCGRAB        = _IOW('E', 0x90, int)
"""

from __future__ import annotations

import errno
import fcntl
import os
import select
import struct
import time
from dataclasses import dataclass
from glob import glob
from typing import Callable, Iterable

EV_SYN = 0
EV_KEY = 1
EV_REL = 2
EV_ABS = 3

SYN_REPORT = 0

REL_X = 0
REL_Y = 1
REL_HWHEEL = 6
REL_WHEEL = 8

BTN_LEFT = 0x110
BTN_RIGHT = 0x111
BTN_MIDDLE = 0x112
BTN_SIDE = 0x113
BTN_EXTRA = 0x114

# Mouse button bit order in the HID report (hid_mouse.c).
MOUSE_BUTTON_BITS = {
    BTN_LEFT: 1 << 0,
    BTN_RIGHT: 1 << 1,
    BTN_MIDDLE: 1 << 2,
    BTN_SIDE: 1 << 3,
    BTN_EXTRA: 1 << 4,
}

_IOC_READ = 2
_IOC_WRITE = 1
_IOC_NRBITS = 8
_IOC_TYPEBITS = 8
_IOC_SIZEBITS = 14
_IOC_NRSHIFT = 0
_IOC_TYPESHIFT = _IOC_NRSHIFT + _IOC_NRBITS
_IOC_SIZESHIFT = _IOC_TYPESHIFT + _IOC_TYPEBITS
_IOC_DIRSHIFT = _IOC_SIZESHIFT + _IOC_SIZEBITS


def _ioc(direction: int, ev_type: str, nr: int, size: int) -> int:
    return (
        (direction << _IOC_DIRSHIFT)
        | (ord(ev_type) << _IOC_TYPESHIFT)
        | (nr << _IOC_NRSHIFT)
        | (size << _IOC_SIZESHIFT)
    )


def _eviocgname(length: int) -> int:
    return _ioc(_IOC_READ, "E", 0x06, length)


def _eviocgbit(ev: int, length: int) -> int:
    return _ioc(_IOC_READ, "E", 0x20 + ev, length)


_EVIOCGRAB = _ioc(_IOC_WRITE, "E", 0x90, 4)

# struct input_event on 64-bit Linux: timeval (2 longs) + type + code + value
_INPUT_EVENT = struct.Struct("@llHHi")
_EVENT_SIZE = _INPUT_EVENT.size


@dataclass(frozen=True)
class Event:
    type: int
    code: int
    value: int
    ts: float = 0.0   # kernel event timestamp (CLOCK_REALTIME seconds), 0 if unknown


@dataclass(frozen=True)
class DeviceInfo:
    path: str
    name: str
    is_mouse: bool
    is_keyboard: bool
    has_rel: bool
    has_abs: bool
    key_count: int


def _read_bits(fd: int, ev: int, nbytes: int = 256) -> bytes:
    buf = bytearray(nbytes)
    fcntl.ioctl(fd, _eviocgbit(ev, nbytes), buf, True)
    return bytes(buf)


def _has_bit(bits: bytes, nr: int) -> bool:
    idx = nr // 8
    return idx < len(bits) and bool(bits[idx] & (1 << (nr % 8)))


def _device_name(fd: int) -> str:
    buf = bytearray(256)
    fcntl.ioctl(fd, _eviocgname(256), buf, True)
    raw = bytes(buf).split(b"\0", 1)[0]
    return raw.decode("utf-8", "replace")


def _classify(fd: int, name: str):
    rel = _read_bits(fd, EV_REL, 16)
    keys = _read_bits(fd, EV_KEY, 256)
    abs_bits = _read_bits(fd, EV_ABS, 16)

    has_rel = bool(rel)
    has_abs = bool(abs_bits)
    is_mouse = (
        _has_bit(rel, REL_X)
        and _has_bit(rel, REL_Y)
        and _has_bit(keys, BTN_LEFT)
    )
    # A keyboard has normal typing keys, not just mouse side buttons.
    is_keyboard = (
        _has_bit(keys, 30)   # KEY_A
        and _has_bit(keys, 44)  # KEY_Z
        and _has_bit(keys, 57)  # KEY_SPACE
    )
    key_count = sum(b.bit_count() for b in keys)
    return is_mouse, is_keyboard, has_rel, has_abs, key_count


def input_paths() -> list[str]:
    """Cheaply list /dev/input/event* paths without opening any device."""
    return sorted(glob("/dev/input/event*"), key=_path_sort_key)


def inspect_device(path: str) -> DeviceInfo | None:
    """Open one input device, query its capabilities, then close it.

    Note: closing an evdev fd can take tens of milliseconds on some kernels,
    so this must only be used for initial enumeration or genuinely new paths,
    never on a periodic timer for already-open devices.
    """
    fd = None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        name = _device_name(fd)
        is_mouse, is_keyboard, has_rel, has_abs, key_count = _classify(fd, name)
        return DeviceInfo(
            path=path,
            name=name,
            is_mouse=is_mouse,
            is_keyboard=is_keyboard,
            has_rel=has_rel,
            has_abs=has_abs,
            key_count=key_count,
        )
    except OSError:
        return None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def open_inspected(path: str) -> tuple[DeviceInfo, "EvdevDevice"] | None:
    """Open one device and classify it WITHOUT closing the fd afterwards.

    Returns ``(info, EvdevDevice)`` with the device already open (fd adopted),
    or ``None`` if the node vanished / is unreadable.  Lets the hotplug worker
    inspect and keep a single open fd, avoiding the slow close+reopen dance on
    kernels where USB input open/close can block for a long time.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        name = _device_name(fd)
        is_mouse, is_keyboard, has_rel, has_abs, key_count = _classify(fd, name)
    except OSError:
        try:
            os.close(fd)
        except OSError:
            pass
        return None
    info = DeviceInfo(
        path=path,
        name=name,
        is_mouse=is_mouse,
        is_keyboard=is_keyboard,
        has_rel=has_rel,
        has_abs=has_abs,
        key_count=key_count,
    )
    dev = EvdevDevice(path)
    dev.fd = fd
    dev.name = name
    return info, dev


def list_devices() -> list[DeviceInfo]:
    infos: list[DeviceInfo] = []
    for path in input_paths():
        info = inspect_device(path)
        if info is not None:
            infos.append(info)
    return infos


def _path_sort_key(path: str):
    try:
        return int(path.rsplit("event", 1)[1])
    except (IndexError, ValueError):
        return 0


class EvdevDevice:
    """An open evdev device; optionally grabbed exclusively."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.fd = -1
        self.name = ""
        self._leftover = b""
        self._grabbed = False

    def open(self) -> "EvdevDevice":
        self.fd = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK)
        try:
            self.name = _device_name(self.fd)
        except OSError:
            self.name = self.path
        return self

    def fileno(self) -> int:
        return self.fd

    def grab(self) -> None:
        if self.fd < 0:
            raise OSError("设备尚未打开")
        if self._grabbed:
            return
        try:
            fcntl.ioctl(self.fd, _EVIOCGRAB, 1)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EPERM):
                raise PermissionError(
                    f"无法独占 {self.path}（{self.name}）：权限不足；"
                    "请把用户加入 input 组并重新登录"
                ) from exc
            raise
        self._grabbed = True

    def ungrab(self) -> None:
        if self.fd >= 0 and self._grabbed:
            try:
                fcntl.ioctl(self.fd, _EVIOCGRAB, 0)
            except OSError:
                pass
            self._grabbed = False

    def close(self) -> None:
        self.ungrab()
        if self.fd >= 0:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = -1

    def read_events(self) -> list[Event]:
        """Read currently available events (non-blocking)."""
        events: list[Event] = []
        if self.fd < 0:
            return events
        while True:
            try:
                data = os.read(self.fd, _EVENT_SIZE * 64)
            except BlockingIOError:
                break
            except OSError as exc:
                if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    break
                # ENODEV (and other hard errors) propagate so the daemon can
                # drop the vanished device instead of spinning on its fd.
                raise
            if not data:
                break
            data = self._leftover + data
            complete = len(data) - (len(data) % _EVENT_SIZE)
            self._leftover = data[complete:]
            for off in range(0, complete, _EVENT_SIZE):
                _sec, _usec, ev_type, code, value = _INPUT_EVENT.unpack_from(data, off)
                ts = float(_sec) + float(_usec) / 1_000_000.0 if _sec else 0.0
                events.append(Event(ev_type, code, value, ts))
        return events


_VIRTUAL_MARKERS = ("uinput", "fake", "ydotool", "rustdesk", "virtual")
# Remote-control virtual input devices (produced by RustDesk's uinput server).
# They are excluded from normal auto-selection so they never replace the
# physical keyboard/mouse, but are added to the selected set on top of the
# physical devices so remote input can also be grabbed/forwarded to the tablet.
_REMOTE_MARKERS = ("rustdesk", "fake-mouse")


def is_virtual_device(d: DeviceInfo) -> bool:
    name = d.name.lower()
    return any(marker in name for marker in _VIRTUAL_MARKERS)


def is_remote_input_device(d: DeviceInfo) -> bool:
    name = d.name.lower()
    return any(marker in name for marker in _REMOTE_MARKERS)


def remote_input_candidates(infos: list[DeviceInfo], kind: str) -> list[DeviceInfo]:
    """RustDesk (and similar) virtual keyboards/mice for the given kind."""
    if kind == "mouse":
        pool = [d for d in infos if d.is_mouse]
    else:
        pool = [d for d in infos if d.is_keyboard]
    return [d for d in pool if is_remote_input_device(d)]


def real_candidates(infos: list[DeviceInfo], kind: str) -> list[DeviceInfo]:
    """All non-virtual devices matching kind (mouse or keyboard)."""
    if kind == "mouse":
        candidates = [d for d in infos if d.is_mouse and not d.is_keyboard]
        if not candidates:
            candidates = [d for d in infos if d.is_mouse]
    else:
        candidates = [d for d in infos if d.is_keyboard and not d.is_mouse]
        if not candidates:
            candidates = [d for d in infos if d.is_keyboard]
    filtered = [d for d in candidates if not is_virtual_device(d)]
    return filtered or candidates


def find_saved_devices(
    names: Iterable[str] | None,
    infos: list[DeviceInfo],
    kind: str,
) -> list[DeviceInfo] | None:
    """Match saved device names of a kind; None unless all names still exist."""
    wanted = [n for n in (names or []) if n]
    if not wanted:
        return None
    if kind == "mouse":
        pool = [d for d in infos if d.is_mouse]
    else:
        pool = [d for d in infos if d.is_keyboard]
    matches = [d for d in pool if d.name in wanted and not is_virtual_device(d)]
    found = {d.name for d in matches}
    if not set(wanted).issubset(found):
        return None
    return matches


def resolve_device_args(
    specs: Iterable[str] | None,
    infos: list[DeviceInfo],
    kind: str,
) -> list[DeviceInfo]:
    """Resolve --mouse/--keyboard arguments (comma-separated path or name).

    kind is "mouse" or "keyboard". If specs is empty, auto-select matching
    non-virtual devices; if none match, raise ValueError.
    """
    wanted = [s.strip() for spec in (specs or []) for s in spec.split(",") if s.strip()]
    if wanted:
        result = []
        for item in wanted:
            match = next((d for d in infos if d.path == item), None)
            if match is None:
                match = next((d for d in infos if d.name == item), None)
            if match is None:
                raise ValueError(f"找不到输入设备：{item}")
            result.append(match)
        return result

    matches = real_candidates(infos, kind)
    if not matches:
        matches = remote_input_candidates(infos, kind)
    if not matches:
        raise ValueError(f"找不到{kind}输入设备；请用 --{kind} /dev/input/eventX")
    return matches


def probe_inputs(
    infos: list[DeviceInfo],
    seconds: float,
    need_mouse: bool,
    need_keyboard: bool,
) -> tuple[list[DeviceInfo], list[DeviceInfo]]:
    """Passively watch all real input devices for recent user activity.

    No EVIOCGRAB is used, so the desktop keeps receiving input normally.
    Returns (active_mice, active_keyboards) as DeviceInfo lists.
    """
    mouse_cands = real_candidates(infos, "mouse") if need_mouse else []
    kbd_cands = real_candidates(infos, "keyboard") if need_keyboard else []
    by_path: dict[str, DeviceInfo] = {}
    kind_by_path: dict[str, str] = {}
    for d in mouse_cands:
        by_path[d.path] = d
        kind_by_path[d.path] = "mouse"
    for d in kbd_cands:
        if d.path not in by_path or kind_by_path[d.path] != "keyboard":
            by_path[d.path] = d
            kind_by_path.setdefault(d.path, "keyboard")
    if not by_path:
        return [], []

    opened: dict[int, tuple[str, EvdevDevice]] = {}
    for path, info in by_path.items():
        try:
            dev = EvdevDevice(path).open()
        except OSError:
            continue
        opened[dev.fd] = (kind_by_path.get(path, ""), dev)

    active_mouse: set[str] = set()
    active_kbd: set[str] = set()
    deadline = time.monotonic() + max(0.0, seconds)
    try:
        while time.monotonic() < deadline:
            if ((not need_mouse or active_mouse)
                    and (not need_keyboard or active_kbd)):
                break
            remaining = max(0.0, deadline - time.monotonic())
            try:
                ready, _, _ = select.select(list(opened), [], [], min(0.2, remaining))
            except OSError:
                break
            for fd in ready:
                kind, dev = opened[fd]
                try:
                    events = dev.read_events()
                except OSError:
                    continue
                for ev in events:
                    if kind == "mouse":
                        if ev.type == EV_REL and ev.code in (REL_X, REL_Y) and ev.value:
                            active_mouse.add(dev.path)
                        elif (ev.type == EV_KEY and ev.code in MOUSE_BUTTON_BITS
                              and ev.value == 1):
                            active_mouse.add(dev.path)
                    elif kind == "keyboard":
                        if (ev.type == EV_KEY and ev.value == 1
                                and ev.code < BTN_LEFT):
                            active_kbd.add(dev.path)
    finally:
        for _kind, dev in opened.values():
            dev.close()

    mice = [d for d in mouse_cands if d.path in active_mouse]
    kbs = [d for d in kbd_cands if d.path in active_kbd]
    return mice, kbs
