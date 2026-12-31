"""PC <-> Android clipboard synchronization over the scrcpy control channel.

The scrcpy server runs with clipboard_autosync=true, so it sends a
TYPE_CLIPBOARD device message whenever the Android clipboard changes. We poll
the PC clipboard (Wayland wl-paste/wl-copy, KDE Klipper's D-Bus interface, or
X11 xclip) and send TYPE_SET_CLIPBOARD when it changes.

Only text is synchronized. The clipboard contents are never printed to the
terminal (only their character count, and only when verbose is requested by
the caller).
"""

from __future__ import annotations

import shutil
import subprocess
import threading
from typing import Callable

from .protocol import MAX_CLIPBOARD_TEXT_BYTES

_SUBPROCESS_TIMEOUT = 2.0


def _is_file_or_special_type(mime: str) -> bool:
    """Clipboard MIME types that are not plain text (files, URIs, images…)."""
    t = mime.strip().lower()
    return (
        "uri-list" in t
        or t.startswith("x-special/")
        or "copied-files" in t
        or "x-kde" in t
        or "kde-" in t
    )


def choose_text_type(types: list[str]) -> str | None:
    """Pick a plain-text MIME type, refusing file/URI clipboards.

    A copied file set often offers text/plain as a fallback next to
    text/uri-list / x-special/*; refusing whenever a file MIME is present
    keeps us from pasting a URI list as text.
    """
    if not types:
        return None
    lowered = [t.strip().lower() for t in types]
    if any(_is_file_or_special_type(t) for t in lowered):
        return None
    for candidate in ("text/plain;charset=utf-8", "text/plain", "utf8_string", "text"):
        for original in types:
            if original.strip().lower() == candidate:
                return original.strip()
    return None


def is_safe_plain_text(text: str) -> bool:
    """Last-line guard for backends that don't expose MIME types."""
    if not text or "\x00" in text:
        return False
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return True
    if any(
        line.startswith(("x-special/", "application/x-kde"))
        for line in lines
    ):
        return False
    # file:// URI lists (including the copy\nfile://... GNOME/Dolphin form)
    if all(line.startswith(("file://", "smb://")) for line in lines):
        return False
    if lines[0].lower() in ("copy", "cut") and any(
        line.startswith("file://") for line in lines[1:]
    ):
        return False
    return True


class ClipboardBackend:
    name = "none"

    def get(self) -> str | None:
        raise NotImplementedError

    def set(self, text: str) -> bool:
        raise NotImplementedError


class WlClipboard(ClipboardBackend):
    """wl-clipboard (Wayland, KDE Plasma Wayland, etc.)."""

    name = "wl-clipboard"

    def __init__(self, paste: str | None = None, copy: str | None = None):
        self.paste = paste or shutil.which("wl-paste")
        self.copy = copy or shutil.which("wl-copy")
        if not self.paste or not self.copy:
            raise RuntimeError("未安装 wl-paste / wl-copy（sudo apt install wl-clipboard）")

    @staticmethod
    def available() -> bool:
        return bool(
            __import__("os").environ.get("WAYLAND_DISPLAY")
            and shutil.which("wl-paste")
            and shutil.which("wl-copy")
        )

    def _types(self) -> list[str]:
        try:
            r = subprocess.run(
                [self.paste, "--list-types"],
                capture_output=True,
                timeout=_SUBPROCESS_TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired):
            return []
        if r.returncode != 0:
            return []
        return [
            line.strip()
            for line in r.stdout.decode("utf-8", "replace").splitlines()
            if line.strip()
        ]

    def get(self) -> str | None:
        text_type = choose_text_type(self._types())
        if text_type is None:
            return None   # files/URIs, image, or no plain text offered
        try:
            # -n: do not append an extra newline (wl-paste does by default).
            r = subprocess.run(
                [self.paste, "--no-newline", "--type", text_type],
                capture_output=True,
                timeout=_SUBPROCESS_TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if r.returncode != 0 or not r.stdout:
            return None
        try:
            text = r.stdout.decode("utf-8")
        except UnicodeDecodeError:
            return None   # not text (e.g. an image)
        if not is_safe_plain_text(text):
            return None
        return text or None

    def set(self, text: str) -> bool:
        # wl-copy forks a helper that keeps serving the selection. Redirect
        # stdio to DEVNULL so the helper does not keep our pipes open (which
        # would make subprocess.wait() time out).
        try:
            r = subprocess.run(
                [self.copy],
                input=text.encode("utf-8"),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_SUBPROCESS_TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return r.returncode == 0


class KlipperClipboard(ClipboardBackend):
    """KDE Plasma Klipper via D-Bus (qdbus6/qdbus)."""

    name = "klipper"

    def __init__(self, qdbus: str | None = None):
        self.qdbus = qdbus or shutil.which("qdbus6") or shutil.which("qdbus")
        if not self.qdbus:
            raise RuntimeError("未安装 qdbus6/qdbus（sudo apt install qdbus-qt6 或 qdbus）")

    @staticmethod
    def available() -> bool:
        qdbus = shutil.which("qdbus6") or shutil.which("qdbus")
        if not qdbus:
            return False
        try:
            r = subprocess.run(
                [qdbus, "org.kde.klipper", "/klipper"],
                capture_output=True,
                timeout=_SUBPROCESS_TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return r.returncode == 0

    def get(self) -> str | None:
        try:
            r = subprocess.run(
                [
                    self.qdbus,
                    "org.kde.klipper",
                    "/klipper",
                    "org.kde.klipper.klipper.getClipboardContents",
                ],
                capture_output=True,
                timeout=_SUBPROCESS_TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if r.returncode != 0:
            return None
        try:
            text = r.stdout.decode("utf-8")
        except UnicodeDecodeError:
            return None
        # qdbus prints the returned QString followed by one newline. A
        # trailing newline that is part of the clipboard cannot be told apart
        # here; wl-clipboard is preferred on Plasma Wayland for that reason.
        if text.endswith("\n"):
            text = text[:-1]
        if not is_safe_plain_text(text):
            return None
        return text or None

    def set(self, text: str) -> bool:
        try:
            r = subprocess.run(
                [
                    self.qdbus,
                    "org.kde.klipper",
                    "/klipper",
                    "org.kde.klipper.klipper.setClipboardContents",
                    text,
                ],
                capture_output=True,
                timeout=_SUBPROCESS_TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return r.returncode == 0


class XclipClipboard(ClipboardBackend):
    """X11 / XWayland xclip."""

    name = "xclip"

    def __init__(self, xclip: str | None = None):
        self.xclip = xclip or shutil.which("xclip")
        if not self.xclip:
            raise RuntimeError("未安装 xclip（sudo apt install xclip）")

    @staticmethod
    def available() -> bool:
        return bool(__import__("os").environ.get("DISPLAY") and shutil.which("xclip"))

    def get(self) -> str | None:
        try:
            r = subprocess.run(
                [self.xclip, "-selection", "clipboard", "-o", "-target", "TARGETS"],
                capture_output=True,
                timeout=_SUBPROCESS_TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if r.returncode != 0 or not r.stdout:
            return None
        types = [
            line.strip()
            for line in r.stdout.decode("utf-8", "replace").splitlines()
            if line.strip()
        ]
        target = choose_text_type(types)
        if target is None:
            return None
        try:
            r = subprocess.run(
                [self.xclip, "-selection", "clipboard", "-o", "-target", target],
                capture_output=True,
                timeout=_SUBPROCESS_TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if r.returncode != 0 or not r.stdout:
            return None
        try:
            text = r.stdout.decode("utf-8")
        except UnicodeDecodeError:
            return None
        if not is_safe_plain_text(text):
            return None
        return text or None

    def set(self, text: str) -> bool:
        try:
            r = subprocess.run(
                [self.xclip, "-selection", "clipboard", "-i"],
                input=text.encode("utf-8"),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_SUBPROCESS_TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return r.returncode == 0


def detect_backend(explicit: str | None = None) -> ClipboardBackend:
    """Pick a clipboard backend.

    explicit: None/'auto', 'wl', 'klipper' or 'xclip'.
    Order for auto: wl-clipboard (Wayland) -> Klipper -> xclip.
    """
    choice = (explicit or "auto").lower()
    if choice in ("wl", "wl-clipboard", "wayland"):
        if not WlClipboard.available():
            raise RuntimeError("wl-clipboard 不可用（sudo apt install wl-clipboard）")
        return WlClipboard()
    if choice == "klipper":
        if not KlipperClipboard.available():
            raise RuntimeError("Klipper 的 D-Bus 服务不可用")
        return KlipperClipboard()
    if choice == "xclip":
        if not XclipClipboard.available():
            raise RuntimeError("xclip 不可用（sudo apt install xclip）")
        return XclipClipboard()
    if choice != "auto":
        raise ValueError(f"未知的剪贴板后端 {explicit!r}")

    if WlClipboard.available():
        return WlClipboard()
    if KlipperClipboard.available():
        return KlipperClipboard()
    if XclipClipboard.available():
        return XclipClipboard()
    raise RuntimeError(
        "找不到可用的剪贴板后端（需要 wl-clipboard、Klipper D-Bus 或 xclip）"
    )


class ClipboardSync:
    """Two-way text clipboard sync over a ScrcpyControl connection."""

    def __init__(
        self,
        control,
        backend: ClipboardBackend,
        log: Callable[[str], None] = print,
        interval: float = 0.4,
        initial_sync: bool = True,
    ) -> None:
        self.control = control
        self.backend = backend
        self.log = log
        self.interval = max(0.1, float(interval))
        self.initial_sync = initial_sync

        self._lock = threading.Lock()
        self._last_pc: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._warned_get = False
        self._last_slow_log = 0.0

    def _safe_get(self) -> str | None:
        import time as _time

        started = _time.monotonic()
        try:
            text = self.backend.get()
        except Exception:
            return None
        elapsed = _time.monotonic() - started
        if elapsed > 0.25:
            now = _time.monotonic()
            if now - self._last_slow_log > 2.0:
                self._last_slow_log = now
                self.log(
                    f"[诊断] 剪贴板读取耗时 {elapsed * 1000:.0f}ms"
                    f"（{self.backend.name} 子进程/桌面剪贴板响应慢）"
                )
        if text is None or text == "" or not is_safe_plain_text(text):
            return None
        return text

    def start(self) -> None:
        """Send the current PC clipboard (optional) and start polling."""
        if self.initial_sync:
            text = self._safe_get()
            if text is not None:
                with self._lock:
                    self._last_pc = text
                    try:
                        self.control.set_device_clipboard(text)
                    except Exception as exc:
                        self.log(f"警告：初次剪贴板同步失败：{exc}")
        self._thread = threading.Thread(
            target=self._run, name="tabbridge-clipboard", daemon=True
        )
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            self.poll_once()

    def poll_once(self) -> None:
        """Check for a PC clipboard change and push it to Android."""
        with self._lock:
            text = self._safe_get()
            if text is None or text == self._last_pc:
                return
            self._last_pc = text
            try:
                self.control.set_device_clipboard(text)
            except Exception as exc:
                self.log(f"警告：剪贴板 电脑 → 平板 失败：{exc}")

    def on_device_clipboard(self, text: str) -> None:
        """Handle a TYPE_CLIPBOARD message from Android."""
        if not text:
            return
        with self._lock:
            if text == self._last_pc:
                return
            self._last_pc = text
            ok = self.backend.set(text)
            if not ok:
                self.log("警告：无法写入电脑剪贴板")
                self._last_pc = None

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=max(1.0, self.interval * 3))
        self._thread = None
