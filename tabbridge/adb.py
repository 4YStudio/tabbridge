"""ADB + scrcpy-server control connection (control-only, no video/audio).

The bundled ``android/scrcpy-server`` is scrcpy 5.1's server, built from the
scrcpy checkout with server/build_without_gradle.sh. It is launched with
video=false audio=false and exposes exactly one control socket through
``adb forward``; TabBridge sends UHID_CREATE / UHID_INPUT messages over it.
"""

from __future__ import annotations

import errno
import os
import random
import re
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

from .protocol import (
    DeviceMessageStream,
    create_devices,
    destroy_devices,
    get_clipboard as serialize_get_clipboard,
    set_clipboard as serialize_set_clipboard,
)

# Must match BuildConfig.VERSION_NAME of the bundled scrcpy-server.
SCRCPY_SERVER_VERSION = "5.1"

_DEVICE_SERVER_PATH = "/data/local/tmp/scrcpy-server.jar"
_SOCKET_PREFIX = "scrcpy_"


def find_adb() -> str:
    env = os.environ.get("ADB")
    if env:
        return env
    found = shutil.which("adb")
    if found:
        return found
    raise RuntimeError("未找到 adb：请安装 adb（sudo apt install adb）或设置环境变量 ADB")


def default_server_path() -> Path:
    return Path(__file__).resolve().parent / "data" / "scrcpy-server"


def prefer_libusb_backend() -> None:
    """Ask adb to use its libusb backend (no periodic USB device polling).

    The legacy Linux USB backend polls every USB device about once per second
    ("device poll").  Opening a device on a runtime-suspended USB controller
    wakes its PCIe controller (pci_power_up / hub_activate, ~100-200 ms) over
    and over, which can stall input devices sharing the same PCIe root port
    and cause periodic mouse freezes.  libusb uses hotplug events instead.
    Can be disabled with TABBRIDGE_ADB_LIBUSB=0.
    """
    if os.environ.get("TABBRIDGE_ADB_LIBUSB", "1").strip().lower() in (
        "0", "false", "no", "off",
    ):
        return
    os.environ.setdefault("ADB_LIBUSB", "1")


def _classify_adb_server_threads(names: list[str]) -> str:
    lowered = {n.strip().lower() for n in names}
    if "libusb hotplug" in lowered or "libusb_event" in lowered:
        return "libusb"
    if "device poll" in lowered:
        return "legacy"
    return "unknown"


def _adb_server_backend() -> str | None:
    """Return 'libusb' / 'legacy' for the running adb server, or None."""
    my_uid = os.getuid()
    try:
        entries = os.listdir("/proc")
    except OSError:
        return None
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            if os.stat(f"/proc/{entry}").st_uid != my_uid:
                continue
            cmdline = open(f"/proc/{entry}/cmdline", "rb").read()
            joined = cmdline.replace(b"\0", b" ").decode("utf-8", "ignore")
            if "adb" not in joined or "fork-server" not in joined:
                continue
            task_dir = f"/proc/{entry}/task"
            comms = []
            for tid in os.listdir(task_dir):
                try:
                    comms.append(open(f"{task_dir}/{tid}/comm").read().strip())
                except OSError:
                    pass
            kind = _classify_adb_server_threads(comms)
            if kind != "unknown":
                return kind
        except OSError:
            continue
    return None


def ensure_fast_adb_server(adb: str, log=print) -> bool:
    """Make sure the adb server uses the libusb backend (restart once if needed)."""
    if os.environ.get("TABBRIDGE_ADB_LIBUSB", "1").strip().lower() in (
        "0", "false", "no", "off",
    ):
        return False
    prefer_libusb_backend()
    backend = _adb_server_backend()
    if backend == "libusb":
        return False
    env = dict(os.environ)
    env["ADB_LIBUSB"] = "1"
    if backend is None:
        # No server yet: start it now with libusb so the legacy polling thread
        # never gets created.
        try:
            subprocess.run(
                [adb, "start-server"], env=env, capture_output=True,
                text=True, timeout=15.0, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
        return False
    if backend != "legacy":
        return False
    log("检测到 adb 服务使用旧 USB 轮询后端（每 ~1.2 秒唤醒挂起的 USB 控制器，"
        "可能导致鼠标周期性卡顿）；正在切换到 libusb 后端…")
    try:
        subprocess.run(
            [adb, "kill-server"], env=env, capture_output=True,
            text=True, timeout=10.0, check=False,
        )
        subprocess.run(
            [adb, "start-server"], env=env, capture_output=True,
            text=True, timeout=15.0, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log(f"警告：切换 adb 服务后端失败：{exc}")
        return False
    time.sleep(0.5)  # let the fresh server finish its initial device scan
    if _adb_server_backend() == "libusb":
        log("adb 服务已切换到 libusb 后端（不再周期性轮询 USB 设备）")
        return True
    log("警告：adb 服务仍不是 libusb 后端；如果鼠标仍周期性卡顿，"
        "可手动执行 adb kill-server 后重启 TabBridge")
    return False


def _run(cmd: list[str], timeout: float = 20.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def adb_devices_states(adb: str) -> list[tuple[str, str]]:
    """All entries from ``adb devices`` as (serial, state).

    State is usually ``device``, but can be ``unauthorized`` / ``offline`` /
    ``no permissions`` while a USB device is still waiting for confirmation on
    the tablet.
    """
    r = _run([adb, "devices"])
    if r.returncode != 0:
        raise RuntimeError(f"adb devices 失败：{r.stderr.strip() or r.stdout.strip()}")
    entries: list[tuple[str, str]] = []
    for line in r.stdout.splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) >= 2:
            state = "no permissions" if parts[1] == "no" else parts[1]
            entries.append((parts[0], state))
    return entries


def list_adb_devices(adb: str) -> list[str]:
    return [serial for serial, state in adb_devices_states(adb) if state == "device"]


def is_wireless_serial(serial: str) -> bool:
    """True for an ADB TCP endpoint such as 192.168.1.20:5555."""
    s = (serial or "").strip()
    if not s or s.startswith("usb:") or s.startswith("emulator-"):
        return False
    return ":" in s


def adb_try_connect(adb: str, address: str, timeout: float = 8.0) -> tuple[bool, str]:
    """Run adb connect and verify the endpoint really became a device."""
    out = ""
    try:
        r = _run([adb, "connect", address], timeout=timeout)
        out = (r.stdout + r.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    for _ in range(4):
        try:
            serials = list_adb_devices(adb)
        except RuntimeError:
            serials = []
        if address in serials:
            return True, out
        time.sleep(0.25)
    return False, out or f"adb 未列出 {address}"


def adb_connect(adb: str, address: str) -> str:
    ok, out = adb_try_connect(adb, address, timeout=10.0)
    if not ok:
        raise RuntimeError(
            f"连接 {address} 失败：{out or '未知错误'}。"
            "请确认平板与电脑在同一局域网，并已开启“无线调试”"
        )
    return out or f"connected to {address}"


def _parse_mdns_output(text: str) -> tuple[list[str], list[str]]:
    pairing: list[str] = []
    connecting: list[str] = []
    for line in text.splitlines():
        low = line.lower()
        if "_adb-tls-pairing._tcp" in low:
            target = pairing
        elif "_adb-tls-connect._tcp" in low:
            target = connecting
        else:
            continue
        addr = None
        for token in reversed(line.split()):
            if re.match(r"^\[[0-9a-fA-F:]+\]:\d+$", token) or re.match(
                r"^[0-9a-fA-F:.]+:\d+$", token
            ):
                addr = token
                break
        if addr and addr not in target:
            target.append(addr)
    return pairing, connecting


def mdns_services(adb: str) -> tuple[list[str], list[str]]:
    """(pairing addresses, already-paired connect addresses) via mDNS.

    ``adb mdns services`` is unreliable on Linux (Debian adb 34 often returns
    nothing), so discovery uses raw mDNS / avahi-browse with adb as fallback.
    """
    try:
        from . import mdns as mdns_mod
        services = mdns_mod.discover_services(adb)
        return (
            mdns_mod.addresses(services, "pairing"),
            mdns_mod.addresses(services, "connect"),
        )
    except Exception:
        pass
    try:
        r = _run([adb, "mdns", "services"], timeout=3.0)
    except (OSError, subprocess.TimeoutExpired):
        return [], []
    return _parse_mdns_output((r.stdout or "") + (r.stderr or ""))


def adb_pair(adb: str, address: str, code: str) -> tuple[bool, str]:
    """Run adb pair ADDRESS CODE (Android 11+ wireless debugging)."""
    try:
        r = _run([adb, "pair", address, code], timeout=20.0)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    ok = r.returncode == 0 and "failed" not in out.lower()
    return ok, out


def get_usb_wlan_ip(adb: str, serial: str) -> str | None:
    """Read the tablet's Wi-Fi IPv4 address through a USB ADB connection."""
    try:
        r = _run(
            [adb, "-s", serial, "shell", "ip -4 addr show wlan0 2>/dev/null"],
            timeout=6.0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"inet (\d+\.\d+\.\d+\.\d+)/", r.stdout or "")
    if m:
        return m.group(1)
    try:
        r = _run([adb, "-s", serial, "shell", "ip route 2>/dev/null"], timeout=6.0)
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"\bsrc (\d+\.\d+\.\d+\.\d+)", r.stdout or "")
    return m.group(1) if m else None


def enable_wireless_from_usb(
    adb: str, serial: str, port: int = 5555, log: Callable[[str], None] = print
) -> str:
    """Switch a USB-connected device to classic TCP ADB (adb tcpip 5555).

    Works on many devices (best effort on newer Android builds); the Android
    11+ pairing-code flow is handled by `tabbridge pair` instead.
    """
    if is_wireless_serial(serial):
        raise RuntimeError(f"{serial} 已经是无线地址")
    ip = get_usb_wlan_ip(adb, serial)
    if not ip:
        raise RuntimeError(
            "无法读取平板的 Wi-Fi IP：请确认平板已连接 Wi-Fi（不是只连接了 USB）"
        )
    log(f"正在把 USB 调试切换为无线模式（平板 IP {ip}，端口 {port}）…")
    try:
        r = _run([adb, "-s", serial, "tcpip", str(port)], timeout=10.0)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"adb tcpip 失败：{exc}") from exc
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    if r.returncode != 0:
        raise RuntimeError(f"adb tcpip 失败：{out}")
    time.sleep(1.0)
    address = f"{ip}:{port}"
    ok, connect_out = adb_try_connect(adb, address, timeout=8.0)
    if not ok:
        raise RuntimeError(
            f"已执行 adb tcpip，但连接 {address} 失败：{connect_out or '未知错误'}。"
            "如果平板是较新的 Android，请改用“无线调试”配对码：tabbridge pair"
        )
    return address


def pick_serial(
    adb: str,
    requested: str | None = None,
    preferred: str | None = None,
) -> str:
    """Pick an ADB serial: explicit, remembered, or the only connected one."""
    serials = list_adb_devices(adb)
    if requested and requested != "auto":
        if requested not in serials:
            # Maybe it is an IP:port not connected yet; caller handles --connect.
            raise RuntimeError(
                f"未找到 ADB 设备 {requested!r}（当前已连接：{', '.join(serials) or '无'}）"
            )
        return requested
    if preferred and preferred in serials:
        return preferred
    if not serials:
        raise RuntimeError(
            "没有已连接的 ADB 设备。USB：插线并在平板允许调试；"
            "无线：在平板开启“无线调试”后运行 tabbridge pair"
        )
    if len(serials) == 1:
        return serials[0]
    raise RuntimeError(
        "同时连接了多个 ADB 设备，请用 --serial 指定：" + ", ".join(serials)
    )


def _free_tcp_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
    finally:
        s.close()


class ScrcpyControl:
    """Starts scrcpy-server control (and optional audio) sockets."""

    def __init__(
        self,
        serial: str,
        adb: str | None = None,
        server_path: str | os.PathLike | None = None,
        version: str = SCRCPY_SERVER_VERSION,
        log: Callable[[str], None] = print,
        log_level: str = "warn",
        on_clipboard: Callable[[str], None] | None = None,
        on_ack: Callable[[int], None] | None = None,
        clipboard_autosync: bool = True,
        audio: bool = False,
        audio_source: str = "output",
        audio_codec: str = "raw",
    ) -> None:
        self.serial = serial
        self.adb = adb or find_adb()
        self.server_path = Path(server_path) if server_path else default_server_path()
        self.version = version
        self.log = log
        self.log_level = log_level
        self.on_clipboard = on_clipboard
        self.on_ack = on_ack
        self.clipboard_autosync = clipboard_autosync
        self.audio = audio
        self.audio_source = audio_source
        self.audio_codec = audio_codec

        self._sock: socket.socket | None = None
        self.audio_socket: socket.socket | None = None
        self._send_lock = threading.Lock()
        self._sequence = 0
        self._sequence_lock = threading.Lock()
        self.last_ack: int | None = None
        self._proc: subprocess.Popen[str] | None = None
        self._port: int | None = None
        self._scid: int = 0
        self._socket_name: str = ""
        self._forward_active = False
        self._reader_thread: threading.Thread | None = None
        self._log_thread: threading.Thread | None = None
        self._stderr_lines: list[str] = []
        self._closing = False
        self.lost_error: OSError | None = None

    # -- lifecycle ------------------------------------------------------------

    def start(self) -> "ScrcpyControl":
        if not self.server_path.is_file():
            raise RuntimeError(f"内置 scrcpy-server 不存在：{self.server_path}")
        if not self.server_path.stat().st_size:
            raise RuntimeError(f"内置 scrcpy-server 是空文件：{self.server_path}")

        r = _run(
            [self.adb, "-s", self.serial, "push", str(self.server_path), _DEVICE_SERVER_PATH],
            timeout=30.0,
        )
        if r.returncode != 0:
            raise RuntimeError(f"推送 scrcpy-server 失败：{(r.stderr or r.stdout).strip()}")

        self._scid = random.randrange(1, 0x7FFFFFFF)
        self._socket_name = f"{_SOCKET_PREFIX}{self._scid:08x}"
        self._port = _free_tcp_port()
        r = _run(
            [
                self.adb,
                "-s",
                self.serial,
                "forward",
                f"tcp:{self._port}",
                f"localabstract:{self._socket_name}",
            ]
        )
        if r.returncode != 0:
            self._port = None
            raise RuntimeError(f"adb forward 失败：{(r.stderr or r.stdout).strip()}")
        self._forward_active = True

        params = [
            f"scid={self._scid:08x}",
            f"log_level={self.log_level}",
            "video=false",
            "audio=" + ("true" if self.audio else "false"),
            "control=true",
            "tunnel_forward=true",
            "send_dummy_byte=true",
            "send_device_meta=false",
            "send_frame_meta=" + ("true" if self.audio else "false"),
            "send_stream_meta=" + ("true" if self.audio else "false"),
            "cleanup=false",
            "clipboard_autosync=" + ("true" if self.clipboard_autosync else "false"),
        ]
        if self.audio:
            params += [
                f"audio_source={self.audio_source}",
                f"audio_codec={self.audio_codec}",
            ]
        cmd = [
            self.adb,
            "-s",
            self.serial,
            "shell",
            f"CLASSPATH={_DEVICE_SERVER_PATH}",
            "app_process",
            "/",
            "com.genymobile.scrcpy.Server",
            self.version,
            *params,
        ]
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        self._log_thread = threading.Thread(
            target=self._pump_server_log, name="scrcpy-server-log", daemon=True
        )
        self._log_thread.start()

        audio_sock: socket.socket | None = None
        sock: socket.socket | None = None
        try:
            if self.audio:
                # With audio enabled and video disabled, DesktopConnection
                # accepts the audio socket first (the dummy byte is written
                # on this first socket), then the control socket (no dummy).
                audio_sock = self._connect_tunnel_socket(
                    time.monotonic() + 8.0, expect_dummy=True, label="音频"
                )
            sock = self._connect_tunnel_socket(
                time.monotonic() + 8.0,
                expect_dummy=not self.audio,
                label="控制",
            )
        except RuntimeError:
            if audio_sock is not None:
                try:
                    audio_sock.close()
                except OSError:
                    pass
            self._cleanup_process()
            raise
        self.audio_socket = audio_sock
        self._sock = sock
        self._closing = False
        self.lost_error = None
        self._reader_thread = threading.Thread(
            target=self._drain_server_messages, name="scrcpy-control-reader", daemon=True
        )
        self._reader_thread.start()

        # Create our external keyboard and mouse immediately. If this Android
        # version refuses UHID, the server exits and closes the socket.
        try:
            self.send(create_devices())
            time.sleep(0.25)
            if self._proc.poll() is not None:
                raise OSError("scrcpy-server 在创建 UHID 设备后退出了")
        except OSError as exc:
            self.close()
            raise RuntimeError(
                "scrcpy-server 在创建 UHID 键鼠时关闭了控制连接："
                f"{exc}\n" + "\n".join(self._stderr_lines[-8:])
            ) from exc
        return self

    def _connect_tunnel_socket(
        self, deadline: float, expect_dummy: bool, label: str
    ) -> socket.socket:
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            if self._proc is not None and self._proc.poll() is not None:
                time.sleep(0.05)
                raise RuntimeError(
                    "scrcpy-server 在连接前退出：\n"
                    + "\n".join(self._stderr_lines[-8:])
                )
            candidate: socket.socket | None = None
            try:
                assert self._port is not None
                candidate = socket.create_connection(("127.0.0.1", self._port), timeout=1.0)
                candidate.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                if expect_dummy:
                    candidate.settimeout(1.5)
                    dummy = candidate.recv(1)
                    if dummy != b"\x00":
                        raise OSError("服务端在发送握手字节前关闭了隧道")
                candidate.settimeout(None)
                return candidate
            except OSError as exc:
                last_error = exc
                if candidate is not None:
                    try:
                        candidate.close()
                    except OSError:
                        pass
                time.sleep(0.08)
        raise RuntimeError(
            f"无法连接 scrcpy-server 的 {label} socket：{last_error}\n"
            + "\n".join(self._stderr_lines[-8:])
        )

    def send(self, data: bytes) -> None:
        if not self._sock:
            raise ConnectionError("控制 socket 尚未连接")
        with self._send_lock:
            started = time.monotonic()
            try:
                self._sock.sendall(data)
            except OSError as exc:
                if not self._closing and self.lost_error is None:
                    self.lost_error = exc
                raise
            elapsed_ms = (time.monotonic() - started) * 1000.0
            if elapsed_ms > 50.0:
                now = time.monotonic()
                if now - getattr(self, "_last_send_diag", 0.0) > 2.0:
                    self._last_send_diag = now
                    self.log(
                        f"[诊断] 控制通道发送阻塞 {elapsed_ms:.0f}ms"
                        f"（{len(data)} 字节；ADB/服务端或本机调度变慢）"
                    )

    def check_alive(self) -> OSError | None:
        """Return an OSError if the control connection is known to be dead."""
        if self._closing:
            return None
        if self.lost_error is not None:
            return self.lost_error
        if self._sock is None:
            return OSError(errno.EPIPE, "控制连接已关闭")
        proc = self._proc
        if proc is not None and proc.poll() is not None:
            return OSError(
                errno.ECONNRESET,
                f"scrcpy-server 已退出（退出码 {proc.returncode}）",
            )
        return None

    def set_device_clipboard(self, text: str, paste: bool = False) -> int:
        """Send TYPE_SET_CLIPBOARD; returns the request sequence number."""
        with self._sequence_lock:
            self._sequence = (self._sequence + 1) & 0xFFFFFFFFFFFFFFFF
            sequence = self._sequence or 1
            self._sequence = sequence
        self.send(serialize_set_clipboard(text, sequence, paste))
        return sequence

    def request_clipboard(self) -> None:
        """Ask the server for the current Android clipboard.

        Only produces a TYPE_CLIPBOARD reply when clipboard_autosync=False;
        in autosync mode the server already sends changes on its own.
        """
        self.send(serialize_get_clipboard(0))

    def _pump_server_log(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        try:
            for line in proc.stdout:
                line = line.rstrip("\n")
                if not line:
                    continue
                self._stderr_lines.append(line)
                if len(self._stderr_lines) > 100:
                    del self._stderr_lines[:-100]
                self.log(f"[scrcpy-server] {line}")
        except (OSError, ValueError):
            pass

    def _drain_server_messages(self) -> None:
        """Read device->client messages (clipboard, acks, UHID output)."""
        assert self._sock is not None
        parser = DeviceMessageStream()
        try:
            while not self._closing:
                data = self._sock.recv(4096)
                if not data:
                    break
                try:
                    events = list(parser.feed(data))
                except ValueError as exc:
                    self.log(f"警告：解析 scrcpy 设备消息出错：{exc}")
                    break
                for event in events:
                    kind = event[0]
                    if kind == "clipboard":
                        if self.on_clipboard is not None:
                            try:
                                self.on_clipboard(event[1])
                            except Exception as exc:
                                self.log(f"警告：剪贴板回调失败：{exc}")
                    elif kind == "ack":
                        self.last_ack = event[1]
                        if self.on_ack is not None:
                            try:
                                self.on_ack(event[1])
                            except Exception:
                                pass
                    # UHID output messages (keyboard LEDs) are drained/ignored.
        except OSError:
            pass
        if not self._closing and self.lost_error is None:
            self.lost_error = OSError(errno.EPIPE, "与平板的控制连接已断开")

    def _cleanup_process(self) -> None:
        proc = self._proc
        if proc is not None:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    try:
                        proc.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        pass
        if self._log_thread is not None and self._log_thread.is_alive():
            self._log_thread.join(timeout=0.5)
        self._proc = None

    def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        try:
            if self._sock:
                try:
                    self.send(destroy_devices())
                except (OSError, ConnectionError):
                    pass
                try:
                    self._sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    self._sock.close()
                except OSError:
                    pass
                self._sock = None
            audio = self.audio_socket
            self.audio_socket = None
            if audio is not None:
                try:
                    audio.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    audio.close()
                except OSError:
                    pass
        finally:
            if self._forward_active and self._port is not None:
                try:
                    _run(
                        [
                            self.adb,
                            "-s",
                            self.serial,
                            "forward",
                            "--remove",
                            f"tcp:{self._port}",
                        ],
                        timeout=10.0,
                    )
                except Exception:
                    pass
                self._forward_active = False
            self._cleanup_process()

    def __enter__(self) -> "ScrcpyControl":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
