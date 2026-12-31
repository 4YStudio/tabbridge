"""X11/XWayland cursor query and monitor-edge detection.

On KDE Plasma Wayland the real pointer position is not exposed to normal
Wayland clients, but XWayland (DISPLAY=:1 in a Plasma session) mirrors the
host pointer on its root window. We only read it (XQueryPointer); no input is
injected through X11.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import re
import subprocess
from dataclasses import dataclass


@dataclass(frozen=True)
class Monitor:
    name: str
    x: int
    y: int
    w: int
    h: int

    @property
    def x2(self) -> int:
        return self.x + self.w

    @property
    def y2(self) -> int:
        return self.y + self.h

    def __str__(self) -> str:
        return f"{self.name} {self.w}x{self.h}+{self.x}+{self.y}"


_MON_RE = re.compile(
    r"^\s*\d+:\s+[+*]*(\S+)\s+(\d+)/\d+x(\d+)/\d+([+-]\d+)([+-]\d+)\s+(\S+)"
)


def list_monitors() -> list[Monitor]:
    """Ask xrandr --listmonitors for the XWayland monitor layout."""
    try:
        out = subprocess.run(
            ["xrandr", "--listmonitors"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []

    monitors: list[Monitor] = []
    for line in out.splitlines():
        m = _MON_RE.match(line)
        if not m:
            continue
        first_name, w, h, x, y, output_name = m.groups()
        name = output_name if output_name else first_name
        monitors.append(Monitor(name=name, x=int(x), y=int(y), w=int(w), h=int(h)))
    return monitors


class X11Cursor:
    """Reads the XWayland pointer position and checks for edge crossings."""

    def __init__(self, monitor_name: str, side: str = "right", display: str | None = None):
        if side not in ("right", "left", "top", "bottom"):
            raise ValueError("边缘方向必须是 right、left、top 或 bottom")

        monitors = list_monitors()
        mon = next((m for m in monitors if m.name == monitor_name), None)
        if mon is None:
            names = ", ".join(m.name for m in monitors) or "none"
            raise RuntimeError(
                f"在 xrandr 布局中找不到显示器 {monitor_name!r}（可用：{names}）"
            )
        self.monitor = mon
        self.side = side

        lib_name = ctypes.util.find_library("X11") or "libX11.so.6"
        try:
            self._x11 = ctypes.CDLL(lib_name)
        except OSError as exc:
            raise RuntimeError("无法加载 libX11（python3-xlib 或 libx11-6）") from exc

        self._x11.XOpenDisplay.restype = ctypes.c_void_p
        self._x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        self._x11.XDefaultRootWindow.restype = ctypes.c_ulong
        self._x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        self._x11.XQueryPointer.restype = ctypes.c_int
        self._x11.XQueryPointer.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_uint),
        ]
        self._x11.XCloseDisplay.argtypes = [ctypes.c_void_p]

        disp = display.encode() if display else None
        self._dpy = self._x11.XOpenDisplay(disp)
        if not self._dpy:
            raise RuntimeError(
                "无法连接 X11 DISPLAY（确认 DISPLAY 指向 XWayland，例如 :1）"
            )
        self._root = self._x11.XDefaultRootWindow(self._dpy)

    def close(self) -> None:
        if getattr(self, "_dpy", None):
            self._x11.XCloseDisplay(self._dpy)
            self._dpy = None

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    def pointer(self) -> tuple[int, int] | None:
        root_ret = ctypes.c_ulong()
        child_ret = ctypes.c_ulong()
        rx = ctypes.c_int()
        ry = ctypes.c_int()
        wx = ctypes.c_int()
        wy = ctypes.c_int()
        mask = ctypes.c_uint()
        ok = self._x11.XQueryPointer(
            self._dpy,
            self._root,
            ctypes.byref(root_ret),
            ctypes.byref(child_ret),
            ctypes.byref(rx),
            ctypes.byref(ry),
            ctypes.byref(wx),
            ctypes.byref(wy),
            ctypes.byref(mask),
        )
        if not ok:
            return None
        return rx.value, ry.value

    def crossed(self, dx: int, dy: int) -> bool:
        """True if the pointer is at our chosen edge and moving outward."""
        side = self.side
        if side == "right" and dx <= 0:
            return False
        if side == "left" and dx >= 0:
            return False
        if side == "bottom" and dy <= 0:
            return False
        if side == "top" and dy >= 0:
            return False
        if side in ("right", "left") and not dy and not dx:
            return False

        pos = self.pointer()
        if pos is None:
            return False
        x, y = pos
        m = self.monitor
        tol = 2
        if side in ("right", "left"):
            if not (m.y <= y < m.y2):
                return False
            if side == "right":
                return x >= m.x2 - tol and dx > 0
            return x <= m.x + tol and dx < 0
        if not (m.x <= x < m.x2):
            return False
        if side == "bottom":
            return y >= m.y2 - tol and dy > 0
        return y <= m.y + tol and dy < 0
