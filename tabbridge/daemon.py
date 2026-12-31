"""Main input bridge loop: host mode <-> tablet mode.

In host mode the physical keyboard/mouse stay attached to the PC; we only
passively read the selected devices to watch for the toggle key (and,
optionally, for the pointer reaching a monitor edge and being pushed further
outward).

In tablet mode we grab the selected evdev devices exclusively (EVIOCGRAB),
so the PC compositor stops seeing them, and translate their events into HID
reports sent to Android through the scrcpy UHID devices.

The keyboard and mouse are released automatically by the kernel if the
process exits, and we also ungrab explicitly on every exit path.
"""

from __future__ import annotations

import ctypes
import errno
import os
import queue
import select
import signal
import threading
import time
from typing import Callable, Iterable

from . import evdev
from .cursor import X11Cursor
from .inputs import auto_device_lists
from .keymap import KEY_NAME_TO_CODE
from .protocol import UhidKeyboard, UhidMouse


class ConnectionLost(OSError):
    """The scrcpy control socket/tunnel is no longer writable."""


class TabBridge:
    def __init__(
        self,
        control,
        mouse_infos: list[evdev.DeviceInfo],
        keyboard_infos: list[evdev.DeviceInfo],
        toggle_key_name: str = "KEY_INSERT",
        edge: X11Cursor | None = None,
        mouse_scale: float = 1.0,
        toggle_mouse_buttons: Iterable[int] | None = None,
        log: Callable[[str], None] = print,
        auto_discover: bool = False,
        mouse_hz: float = 125.0,
    ) -> None:
        self.control = control
        self.log = log
        self.mouse_scale = float(mouse_scale)
        self.edge = edge
        self.auto_discover = bool(auto_discover)
        self._scan_interval = 2.0
        # Coalesce relative motion to mouse_hz reports per second (like a
        # standard USB mouse) instead of flooding ADB with every 1000 Hz
        # hardware sample. 0 disables coalescing (every SYN_REPORT emitted).
        try:
            self.mouse_hz = float(mouse_hz)
        except (TypeError, ValueError):
            self.mouse_hz = 125.0
        self._mouse_interval = (
            1.0 / max(30.0, min(1000.0, self.mouse_hz)) if self.mouse_hz > 0 else 0.0
        )
        self._coalesce_active = False
        self._pending_mouse = False
        self._force_mouse_flush = False
        self._mouse_flush_at: float | None = None

        # Async hotplug machinery (started in run()): opening/closing evdev
        # nodes can block for hundreds of ms (USB autosuspend resume / kernel
        # close), so it must never run in the input event loop.
        self._hotplug_started = False
        self._hotplug_paths: queue.Queue | None = None
        self._hotplug_ready: queue.Queue | None = None
        self._closer_queue: queue.Queue | None = None
        self._wake_r: int | None = None
        self._wake_w: int | None = None
        self._inotify_fd: int | None = None
        self._last_diag: dict[str, float] = {}
        # path -> [next_try_monotonic or None while in-flight, attempts]
        self._pending_paths: dict[str, list] = {}
        self._pending_max_attempts = 40

        if toggle_key_name not in KEY_NAME_TO_CODE:
            raise ValueError(
                f"未知的切换键 {toggle_key_name!r}；请用 Linux 按键名，"
                "例如 KEY_INSERT、KEY_PAUSE、KEY_F12"
            )
        self.toggle_code = KEY_NAME_TO_CODE[toggle_key_name]
        self.toggle_key_name = toggle_key_name
        # Linux mouse side buttons: BTN_SIDE (back) and/or BTN_EXTRA (forward).
        self.toggle_mouse_codes = set(toggle_mouse_buttons or ())

        self.mouse_devices = [evdev.EvdevDevice(d.path).open() for d in mouse_infos]
        self.keyboard_devices = [evdev.EvdevDevice(d.path).open() for d in keyboard_infos]
        self.devices = self.mouse_devices + self.keyboard_devices
        if not self.devices:
            raise ValueError("没有选择任何输入设备")
        # Remember every event path already classified at startup (including
        # devices deliberately ignored, like audio jack inputs). Without this,
        # every hotplug scan would re-open/re-close all ignored devices.
        self._known_paths = {d.path for d in self.devices}
        if self.auto_discover:
            try:
                self._known_paths |= set(evdev.input_paths())
            except OSError:
                pass

        self.mouse = UhidMouse(self._send)
        self.keyboard = UhidKeyboard(self._send)

        self.mode = "host"          # "host" or "tablet"
        self.connection_lost: OSError | None = None
        # Toggle acts on key *release*: when entering tablet mode the PC has
        # already seen the complete press/release, and when leaving it is
        # still grabbed, so neither side sees a stuck key or key-repeat.
        self._toggle_armed = False
        self._mouse_toggle_armed: int | None = None
        self._edge_guard_until = 0.0
        self._dx = 0
        self._dy = 0
        self._wheel = 0
        self._hwheel = 0
        self._buttons = 0
        self._frac_x = 0.0
        self._frac_y = 0.0

    def _send(self, data: bytes) -> None:
        try:
            self.control.send(data)
        except OSError as exc:
            raise ConnectionLost(exc.errno, str(exc)) from exc

    def _reset_mouse_motion(self) -> None:
        self._dx = self._dy = self._wheel = self._hwheel = 0
        self._frac_x = self._frac_y = 0.0
        self._pending_mouse = False
        self._force_mouse_flush = False
        self._mouse_flush_at = None

    def _flush_mouse(self) -> None:
        """Emit the accumulated mouse movement/buttons as one HID report."""
        pending = (
            self._pending_mouse
            or self._force_mouse_flush
            or bool(self._dx or self._dy or self._wheel or self._hwheel)
        )
        self._pending_mouse = False
        self._force_mouse_flush = False
        self._mouse_flush_at = None
        if not pending:
            return
        fx = self._dx * self.mouse_scale + self._frac_x
        fy = self._dy * self.mouse_scale + self._frac_y
        dx = int(fx)
        dy = int(fy)
        self._frac_x = fx - dx
        self._frac_y = fy - dy
        wheel = self._wheel
        hwheel = self._hwheel
        self._dx = self._dy = self._wheel = self._hwheel = 0
        self.mouse.update(
            buttons=self._buttons,
            dx=dx,
            dy=dy,
            vscroll=wheel,
            hscroll=hwheel,
        )

    # -- mode switches --------------------------------------------------------

    def _grab_all(self) -> None:
        grabbed = []
        failed = []
        for dev in list(self.devices):
            try:
                dev.grab()
                grabbed.append(dev)
            except OSError as exc:
                failed.append((dev, exc))
        for dev, exc in failed:
            self.log(f"警告：无法独占 {dev.path}（{dev.name}）：{exc}；"
                     "该设备在平板模式下仍可能作用于电脑")
        if not grabbed and failed:
            raise OSError("无法独占任何输入设备")

    def _enqueue_close(self, dev) -> None:
        """Close an evdev node away from the input event loop when possible."""
        closer = self._closer_queue
        if closer is not None:
            closer.put(dev)
        else:
            try:
                dev.close()
            except OSError:
                pass

    def _ungrab_all(self) -> None:
        """Release EVIOCGRAB on all devices in parallel.

        On some kernels one ungrab ioctl blocks for 20-50 ms (synchronize_rcu
        in the input core); doing a dozen devices sequentially made leaving
        tablet mode take 400-600 ms.  Parallel ioctls cut it to the slowest
        single device (~50 ms).
        """
        devs = list(self.devices)
        if len(devs) <= 1:
            for dev in devs:
                dev.ungrab()
            return
        threads = []
        for dev in devs:
            thread = threading.Thread(target=dev.ungrab, daemon=True)
            thread.start()
            threads.append(thread)
        for thread in threads:
            thread.join(timeout=2.0)

    def _drop_device(self, dev) -> None:
        """Forget a disconnected input device and close it asynchronously."""
        self.mouse_devices = [d for d in self.mouse_devices if d is not dev]
        self.keyboard_devices = [d for d in self.keyboard_devices if d is not dev]
        self.devices = [d for d in self.devices if d is not dev]
        self._known_paths.discard(dev.path)
        self._enqueue_close(dev)

    def _diag(self, key: str, message: str, min_interval: float = 2.0) -> None:
        now = time.monotonic()
        if now - self._last_diag.get(key, 0.0) < min_interval:
            return
        self._last_diag[key] = now
        self.log(message)

    # -- async hotplug -------------------------------------------------------

    def _setup_inotify(self) -> int | None:
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            libc.inotify_init1.argtypes = [ctypes.c_int]
            libc.inotify_init1.restype = ctypes.c_int
            libc.inotify_add_watch.argtypes = [
                ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32,
            ]
            libc.inotify_add_watch.restype = ctypes.c_int
            fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
            if fd < 0:
                return None
            mask = 0x100 | 0x200 | 0x80 | 0x40 | 0x4  # CREATE DEL MOVED_TO/FROM ATTRIB
            wd = libc.inotify_add_watch(fd, b"/dev/input", mask)
            if wd < 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
                return None
            return fd
        except Exception:
            return None

    def _ensure_workers(self) -> None:
        if self._hotplug_started:
            return
        self._hotplug_started = True
        self._hotplug_paths = queue.Queue()
        self._hotplug_ready = queue.Queue()
        self._closer_queue = queue.Queue()
        try:
            r, w = os.pipe()
            os.set_blocking(r, False)
            os.set_blocking(w, False)
            self._wake_r, self._wake_w = r, w
        except OSError:
            self._wake_r = self._wake_w = None
        threading.Thread(
            target=self._closer_loop, name="tabbridge-evdev-close", daemon=True
        ).start()
        threading.Thread(
            target=self._hotplug_worker, name="tabbridge-hotplug", daemon=True
        ).start()
        self._inotify_fd = self._setup_inotify()
        if self._inotify_fd is None:
            # Without inotify, poll the cheap /dev/input glob more often; the
            # expensive open/close happens in the worker thread.
            self._scan_interval = min(self._scan_interval, 0.5)

    def _closer_loop(self) -> None:
        assert self._closer_queue is not None
        while True:
            dev = self._closer_queue.get()
            if dev is None:
                break
            try:
                dev.close()
            except Exception:
                pass

    def _hotplug_worker(self) -> None:
        assert self._hotplug_paths is not None
        assert self._hotplug_ready is not None
        while True:
            path = self._hotplug_paths.get()
            if path is None:
                break
            try:
                opened = evdev.open_inspected(path)
            except Exception:
                opened = None
            if opened is None:
                # Usually EACCES/EAGAIN right after udev creates the node
                # (permissions are applied asynchronously). Report the failure
                # so the main loop can retry instead of dropping the device.
                self._hotplug_ready.put((path, None, False, False))
                wake = self._wake_w
                if wake is not None:
                    try:
                        os.write(wake, b"1")
                    except OSError:
                        pass
                continue
            info, dev = opened
            try:
                auto_mice, auto_kbs = auto_device_lists([info])
                is_mouse = any(d.path == path for d in auto_mice)
                is_keyboard = any(d.path == path for d in auto_kbs)
            except Exception:
                is_mouse = is_keyboard = False
            if not is_mouse and not is_keyboard:
                self._enqueue_close(dev)
                self._hotplug_ready.put((path, "ignore", False, False))
                wake = self._wake_w
                if wake is not None:
                    try:
                        os.write(wake, b"1")
                    except OSError:
                        pass
                continue
            self._hotplug_ready.put((path, dev, is_mouse, is_keyboard))
            wake = self._wake_w
            if wake is not None:
                try:
                    os.write(wake, b"1")
                except OSError:
                    pass

    def _drain_inotify(self) -> None:
        fd = self._inotify_fd
        if fd is None:
            return
        while True:
            try:
                data = os.read(fd, 4096)
            except BlockingIOError:
                break
            except OSError:
                break
            if not data:
                break

    def _integrate_hotplug(self) -> None:
        wake = self._wake_r
        if wake is not None:
            while True:
                try:
                    if not os.read(wake, 4096):
                        break
                except BlockingIOError:
                    break
                except OSError:
                    break
        ready = self._hotplug_ready
        if ready is None:
            return
        added = []
        now = time.monotonic()
        while True:
            try:
                item = ready.get_nowait()
            except queue.Empty:
                break
            if len(item) != 4:
                continue
            path, dev, is_mouse, _is_keyboard = item
            if dev == "ignore":
                self._pending_paths.pop(path, None)
                self._known_paths.add(path)
                continue
            if dev is None:
                pending = self._pending_paths.get(path)
                attempts = (pending[1] if pending else 0) + 1
                if attempts >= self._pending_max_attempts:
                    self._pending_paths.pop(path, None)
                    self._known_paths.add(path)
                    self._diag(
                        f"openfail:{path}",
                        f"警告：输入设备 {path} 多次打开失败，暂时忽略该设备",
                    )
                else:
                    delay = min(2.0, 0.2 * attempts)
                    self._pending_paths[path] = [now + delay, attempts]
                    self._diag(
                        f"openretry:{path}",
                        f"输入设备 {path} 暂未就绪（权限/设备尚未初始化），"
                        f"{delay:.1f}s 后重试（第 {attempts} 次）",
                    )
                continue
            self._pending_paths.pop(path, None)
            self._known_paths.add(path)
            if is_mouse:
                self.mouse_devices.append(dev)
            else:
                self.keyboard_devices.append(dev)
            self.devices.append(dev)
            added.append(dev)
            if self.mode == "tablet":
                try:
                    dev.grab()
                except OSError as exc:
                    self.log(
                        f"警告：无法独占新设备 {dev.path}（{dev.name}）：{exc}"
                    )
        if added:
            self.log("发现新输入设备："
                     + ", ".join(f"{d.path}（{d.name}）" for d in added))

    def _retry_pending(self) -> None:
        """Re-queue device paths whose open failed (e.g. permissions race)."""
        if not self._pending_paths:
            return
        now = time.monotonic()
        queue_paths = self._hotplug_paths
        if queue_paths is None:
            return
        for path, entry in list(self._pending_paths.items()):
            due = entry[0]
            if due is None:
                continue  # in-flight
            if now >= due:
                entry[0] = None
                queue_paths.put(path)

    def _refresh_devices_async(self) -> None:
        """Path-diff scan only; all open/inspect/close work is off-thread."""
        try:
            present = set(evdev.input_paths())
        except OSError as exc:
            self.log(f"警告：重新扫描输入设备失败：{exc}")
            return
        removed = [d for d in list(self.devices) if d.path not in present]
        for dev in removed:
            self._drop_device(dev)
        if removed:
            text = "输入设备已断开：" + ", ".join(
                f"{d.path}（{d.name}）" for d in removed
            )
            if self.mode == "tablet" or not self.mouse_devices or not self.keyboard_devices:
                # Losing the last mouse/keyboard (or any device while grabbed)
                # means toggling back may no longer work from that device.
                missing = []
                if not self.mouse_devices:
                    missing.append("鼠标")
                if not self.keyboard_devices:
                    missing.append("键盘")
                extra = f"（当前已无可用{'/'.join(missing)}）" if missing else ""
                self.log("警告：" + text + extra)
            else:
                self.log(text)
        self._known_paths &= present
        for path in list(self._pending_paths):
            if path not in present:
                self._pending_paths.pop(path, None)
        queued = set()
        for path in sorted(present - self._known_paths, key=evdev._path_sort_key):
            if path in self._pending_paths:
                continue
            queued.add(path)
            self._pending_paths[path] = [None, 0]
        for path in queued:
            if self._hotplug_paths is not None:
                self._hotplug_paths.put(path)

    def _refresh_devices(self) -> None:
        """Cheap hotplug scan: only inspect paths that appear/disappear.

        In the live event loop (async mode) this only diffs the /dev/input
        glob and queues brand-new paths for the worker thread; in direct/sync
        use (unit tests, early setup) it opens and classifies inline.
        """
        if self._hotplug_started:
            self._refresh_devices_async()
            return
        try:
            present = set(evdev.input_paths())
        except OSError as exc:
            self.log(f"警告：重新扫描输入设备失败：{exc}")
            return
        removed = [d for d in list(self.devices) if d.path not in present]
        for dev in removed:
            self._drop_device(dev)
        # Forget vanished paths so a future re-plug at the same eventN is
        # classified again; keep all paths that existed and were ignored.
        self._known_paths &= present
        added = []
        for path in sorted(present - self._known_paths, key=evdev._path_sort_key):
            self._known_paths.add(path)
            info = evdev.inspect_device(path)
            if info is None:
                continue
            auto_mice, auto_kbs = auto_device_lists([info])
            is_mouse = any(d.path == path for d in auto_mice)
            is_keyboard = any(d.path == path for d in auto_kbs)
            if not is_mouse and not is_keyboard:
                continue
            try:
                dev = evdev.EvdevDevice(path).open()
            except OSError as exc:
                self.log(f"警告：无法打开新输入设备 {path}（{info.name}）：{exc}")
                continue
            if is_mouse:
                self.mouse_devices.append(dev)
            else:
                self.keyboard_devices.append(dev)
            self.devices.append(dev)
            added.append(dev)
        if added:
            self.log("发现新输入设备："
                     + ", ".join(f"{d.path}（{d.name}）" for d in added))
            if self.mode == "tablet":
                for dev in added:
                    try:
                        dev.grab()
                    except OSError as exc:
                        self.log(f"警告：无法独占新设备 {dev.path}（{dev.name}）：{exc}")
        if removed:
            self.log("输入设备已断开："
                     + ", ".join(f"{d.path}（{d.name}）" for d in removed))

    def _return_hint(self) -> str:
        hint = f"按 {self.toggle_key_name}"
        if self.toggle_mouse_codes:
            hint += " 或点击鼠标侧键"
        return hint

    def enter_tablet(self, reason: str) -> None:
        if self.mode == "tablet":
            return
        self._grab_all()
        self.mode = "tablet"
        self._toggle_armed = False
        self._mouse_toggle_armed = None
        self._reset_mouse_motion()
        self._buttons = self.mouse.buttons
        self.log(f"已进入平板模式（{reason}）：电脑键鼠已被接管；"
                 f"{self._return_hint()} 返回电脑")

    def leave_tablet(self, reason: str, send_release: bool = True) -> None:
        if self.mode != "tablet":
            return
        # Release anything that might still be held on Android, then hand the
        # physical devices back to the PC. Skip the release reports when the
        # control pipe itself is gone (they would only fail again).
        if send_release:
            try:
                self.mouse.release_all()
                self.keyboard.release_all()
            except OSError as exc:
                self.log(f"警告：无法释放发给平板的按键/鼠标状态：{exc}")
        self._reset_mouse_motion()
        self._buttons = 0
        self._mouse_toggle_armed = None
        t_ungrab = time.monotonic()
        self._ungrab_all()
        ungrab_ms = (time.monotonic() - t_ungrab) * 1000.0
        self.mode = "host"
        if ungrab_ms > 120.0:
            self._diag(
                "ungrab_slow",
                f"[诊断] 解除键鼠独占耗时 {ungrab_ms:.0f}ms（并行解除 {len(self.devices)} 个设备）",
            )
        self._edge_guard_until = time.monotonic() + 1.0
        self.log(f"已回到电脑模式（{reason}）：键鼠已归还电脑")

    # -- event handling -------------------------------------------------------

    def handle_key(self, ev: evdev.Event) -> None:
        if ev.type != evdev.EV_KEY:
            return

        if ev.code == self.toggle_code:
            # Arm on press, switch on release; ignore auto-repeat (value 2).
            # The toggle key itself is never forwarded to Android.
            if ev.value == 1:
                self._toggle_armed = True
            elif ev.value == 0 and self._toggle_armed:
                self._toggle_armed = False
                if self.mode == "host":
                    self.enter_tablet(f"切换键 {self.toggle_key_name}")
                else:
                    self.leave_tablet(f"切换键 {self.toggle_key_name}")
            return

        if self.mode != "tablet":
            return
        if ev.value == 2:       # keyboard auto-repeat is generated by Android
            return
        self.keyboard.key_event(ev.code, ev.value == 1)

    def _handle_mouse_toggle(self, ev: evdev.Event) -> bool:
        """Intercept the configured side button in both modes.

        Like the keyboard toggle, switching happens on release. In host mode
        the physical click is still seen by the PC (evdev events are only
        observed, not grabbed), while in tablet mode the whole press/release
        is captured and never sent to Android.
        """
        if ev.type != evdev.EV_KEY or ev.code not in self.toggle_mouse_codes:
            return False
        if ev.value == 1:
            self._mouse_toggle_armed = ev.code
        elif ev.value == 0:
            if self._mouse_toggle_armed == ev.code:
                self._mouse_toggle_armed = None
                if self.mode == "host":
                    self.enter_tablet(f"鼠标侧键 {ev.code}")
                else:
                    self.leave_tablet(f"鼠标侧键 {ev.code}")
        return True

    def handle_mouse(self, ev: evdev.Event) -> None:
        if self._handle_mouse_toggle(ev):
            return
        if self.mode == "host":
            if self.edge is not None and ev.type == evdev.EV_REL:
                if ev.code == evdev.REL_X and self.edge.side in ("left", "right"):
                    dx, dy = ev.value, 0
                elif ev.code == evdev.REL_Y and self.edge.side in ("top", "bottom"):
                    dx, dy = 0, ev.value
                else:
                    return
                if time.monotonic() < self._edge_guard_until:
                    return
                if self.edge.crossed(dx, dy):
                    self.enter_tablet(f"鼠标越过 {self.edge.monitor.name} 的 "
                                      f"{self.edge.side} 边缘")
            return

        # Tablet mode: accumulate until SYN_REPORT; motion is coalesced to
        # mouse_hz when the event loop is running, while button presses and
        # wheel scrolls flush immediately for responsiveness.
        if ev.type == evdev.EV_REL:
            if ev.code == evdev.REL_X:
                self._dx += ev.value
            elif ev.code == evdev.REL_Y:
                self._dy += ev.value
            elif ev.code == evdev.REL_WHEEL:
                self._wheel += ev.value
                self._force_mouse_flush = True
            elif ev.code == evdev.REL_HWHEEL:
                self._hwheel += ev.value
                self._force_mouse_flush = True
        elif ev.type == evdev.EV_KEY and ev.code in evdev.MOUSE_BUTTON_BITS:
            bit = evdev.MOUSE_BUTTON_BITS[ev.code]
            old_buttons = self._buttons
            if ev.value:
                self._buttons |= bit
            else:
                self._buttons &= ~bit
            if self._buttons != old_buttons:
                self._force_mouse_flush = True
        elif ev.type == evdev.EV_SYN and ev.code == evdev.SYN_REPORT:
            self._pending_mouse = True
            if self._force_mouse_flush or not self._coalesce_active:
                self._flush_mouse()
            elif self._mouse_flush_at is None:
                self._mouse_flush_at = time.monotonic() + self._mouse_interval

    def note_connection_lost(self, exc: OSError) -> None:
        """Handle a dead scrcpy control socket without crashing."""
        self.connection_lost = exc
        if self.mode == "tablet":
            self.leave_tablet("与平板的连接断开", send_release=False)
        self.log(f"警告：与平板的连接已断开（{exc}）；键鼠已归还电脑。"
                 "无线调试端口或连接可能已变化，请重新运行 tabbridge。")

    # -- main loop ------------------------------------------------------------

    def _check_connection(self) -> bool:
        """Detect a dead control connection even while in host mode."""
        checker = getattr(self.control, "check_alive", None)
        if not callable(checker):
            return True
        try:
            err = checker()
        except Exception:
            err = None
        if err is None:
            return True
        if not isinstance(err, OSError):
            err = ConnectionLost(errno.EPIPE, str(err))
        self.note_connection_lost(err)
        return False

    def run(self) -> None:
        self._coalesce_active = self.mouse_hz > 0
        if self.auto_discover:
            self._ensure_workers()
        next_scan = (
            time.monotonic() + self._scan_interval
            if self.auto_discover else None
        )
        while True:
            if not self._check_connection():
                return
            mouse_fds = {d.fd for d in self.mouse_devices}
            keyboard_fds = {d.fd for d in self.keyboard_devices}
            by_fd = {d.fd: d for d in self.devices}
            wake_fd = self._wake_r
            inotify_fd = self._inotify_fd
            wait_fds = list(by_fd)
            if wake_fd is not None:
                wait_fds.append(wake_fd)
            if inotify_fd is not None:
                wait_fds.append(inotify_fd)
            timeout = 0.5
            if next_scan is not None:
                timeout = min(timeout, max(0.0, next_scan - time.monotonic()))
            if self._mouse_flush_at is not None:
                timeout = min(timeout, max(0.0, self._mouse_flush_at - time.monotonic()))
            try:
                t_before_select = time.monotonic()
                ready, _, _ = select.select(wait_fds, [], [], timeout)
                t_after_select = time.monotonic()
            except InterruptedError:
                continue
            except OSError as exc:
                if exc.errno == errno.EINTR:
                    continue
                raise
            if (
                not ready and timeout >= 0.004
                and t_after_select - t_before_select > timeout + 0.05
            ):
                self._diag(
                    "select_overshoot",
                    f"[诊断] 事件循环阻塞：select 超时 {timeout * 1000:.0f}ms "
                    f"实际等待 {(t_after_select - t_before_select) * 1000:.0f}ms"
                    "（可能是 Python GIL / GC 或其他线程）",
                )
            max_age = 0.0
            aged_events = 0
            processed = 0
            burst_count = 0
            for fd in ready:
                if wake_fd is not None and fd == wake_fd:
                    self._integrate_hotplug()
                    continue
                if inotify_fd is not None and fd == inotify_fd:
                    self._drain_inotify()
                    self._refresh_devices()
                    continue
                dev = by_fd.get(fd)
                if dev is None or dev not in self.devices:
                    continue
                try:
                    events = dev.read_events()
                except OSError as exc:
                    if exc.errno == errno.ENODEV:
                        self.log(f"输入设备 {dev.path}（{dev.name}）已断开")
                        self._drop_device(dev)
                        continue
                    raise
                processed += len(events)
                if len(events) > burst_count:
                    burst_count = len(events)
                if events:
                    now_wall = time.time()
                    for ev in events:
                        if ev.ts:
                            age = now_wall - ev.ts
                            if age > max_age:
                                max_age = age
                try:
                    for ev in events:
                        if fd in keyboard_fds:
                            self.handle_key(ev)
                        elif fd in mouse_fds:
                            self.handle_mouse(ev)
                except ConnectionLost as exc:
                    # BrokenPipeError/ConnectionResetError from control.send()
                    # when the ADB tunnel/scrcpy-server died (e.g. wireless ADB
                    # port changed). Release devices and exit gracefully.
                    self.note_connection_lost(exc)
                    return
            self._retry_pending()
            now = time.monotonic()
            if processed:
                process_ms = (now - t_after_select) * 1000.0
                if process_ms > 60.0:
                    self._diag(
                        "process_slow",
                        f"[诊断] 处理输入事件耗时 {process_ms:.0f}ms"
                        f"（{processed} 个事件，{len(ready)} 个唤醒源）",
                    )
            if max_age > 0.12:
                aged_events += processed
                self._diag(
                    "event_lag",
                    f"[诊断] 输入事件排队延迟 {max_age * 1000:.0f}ms"
                    f"（内核已产生 {aged_events} 个事件后才被读取；"
                    "说明事件循环或内核/系统层卡住）",
                )
            if burst_count >= 50:
                self._diag(
                    "event_burst",
                    f"[诊断] 单次从输入设备读取到 {burst_count} 个事件"
                    f"（共 {processed} 个；可能是 USB/内核层批量补发，"
                    "或主循环此前被阻塞）",
                )
            if self._mouse_flush_at is not None and now >= self._mouse_flush_at:
                t_flush = time.monotonic()
                try:
                    self._flush_mouse()
                except ConnectionLost as exc:
                    self.note_connection_lost(exc)
                    return
                flush_ms = (time.monotonic() - t_flush) * 1000.0
                if flush_ms > 50.0:
                    self._diag(
                        "flush_slow",
                        f"[诊断] 发送鼠标批量报告耗时 {flush_ms:.0f}ms",
                    )
            if next_scan is not None and now >= next_scan:
                t_scan = time.monotonic()
                self._refresh_devices()
                scan_ms = (time.monotonic() - t_scan) * 1000.0
                if scan_ms > 40.0:
                    self._diag(
                        "scan_slow",
                        f"[诊断] 输入设备热插拔扫描耗时 {scan_ms:.0f}ms",
                    )
                next_scan = time.monotonic() + self._scan_interval

    def close(self) -> None:
        try:
            if self.mode == "tablet":
                self.leave_tablet("shutdown")
        finally:
            for dev in self.devices:
                dev.close()


def resolve_toggle_key(name: str) -> int:
    if name not in KEY_NAME_TO_CODE:
        raise ValueError(f"未知按键名：{name}")
    return KEY_NAME_TO_CODE[name]
