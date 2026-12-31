"""USB reverse tethering via Gnirehtet (share the PC network with the tablet).

Gnirehtet (Genymobile, Apache-2.0) runs a relay server on the PC and an Android
VpnService app on the device; the app's traffic reaches the relay through the
ADB connection (`adb reverse`), so the tablet gets the PC's network without
Wi-Fi / USB tethering.

The bundled binary + apk live in ``tabbridge/data/gnirehtet``.  This module
keeps the process lifecycle: start with ``gnirehtet run <serial>`` (installs
the apk if needed, starts the client, runs the relay) and stop it cleanly
(``SIGTERM`` -> gnirehtet stops the Android client, plus an explicit
``gnirehtet stop`` fallback).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

_NOISY_PREFIXES = (
    "TcpConnection:",
    "UdpConnection:",
    "Dropping invalid packet",
    "Dropping ",
)


def _data_dir() -> Path:
    return Path(__file__).resolve().parent / "data" / "gnirehtet"


def _runtime_dir() -> Path:
    from .state import state_dir

    return state_dir() / "bin"


def gnirehtet_binary() -> Path | None:
    """Return an executable gnirehtet binary path (bundled, copied if needed)."""
    src = _data_dir() / "gnirehtet"
    if not src.is_file():
        found = shutil.which("gnirehtet")
        return Path(found) if found else None
    if os.access(src, os.X_OK):
        return src
    # Installed package data may lose the execute bit: copy to state dir.
    dst = _runtime_dir() / "gnirehtet"
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        if (not dst.is_file()) or dst.stat().st_size != src.stat().st_size:
            shutil.copyfile(src, dst)
        os.chmod(dst, 0o755)
        return dst
    except OSError:
        return None


def gnirehtet_apk() -> Path | None:
    apk = _data_dir() / "gnirehtet.apk"
    return apk if apk.is_file() else None


def is_installed(adb: str, serial: str, timeout: float = 10.0) -> bool:
    try:
        r = subprocess.run(
            [adb, "-s", serial, "shell", "pm", "list", "packages",
             "com.genymobile.gnirehtet"],
            capture_output=True, text=True, timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return "com.genymobile.gnirehtet" in (r.stdout or "")


class GnirehtetTether:
    """Owns one ``gnirehtet run <serial>`` process."""

    def __init__(
        self,
        adb: str,
        serial: str,
        log: Callable[[str], None] = print,
        port: int | None = None,
    ) -> None:
        self.adb = adb
        self.serial = serial
        self.log = log
        self.port = port
        self.proc: subprocess.Popen[str] | None = None
        self._reader: threading.Thread | None = None
        self._stopped = False
        self._suppressed = 0

    def _env(self) -> dict:
        env = dict(os.environ)
        # gnirehtet invokes "adb" from PATH; make sure our adb comes first.
        adb_dir = str(Path(self.adb).resolve().parent) if self.adb else ""
        if adb_dir:
            env["PATH"] = adb_dir + os.pathsep + env.get("PATH", "")
        env.setdefault("ADB", self.adb)
        apk = gnirehtet_apk()
        if apk is not None:
            # gnirehtet installs the apk from GNIREHTET_APK when set.
            env["GNIREHTET_APK"] = str(apk)
        return env

    def _emit_filtered(self, line: str) -> None:
        text = line.strip()
        if not text:
            return
        for prefix in _NOISY_PREFIXES:
            if prefix in text:
                self._suppressed += 1
                if self._suppressed == 1 or self._suppressed % 200 == 0:
                    self.log(f"[gnirehtet] （已省略 {self._suppressed} 条连接日志）")
                return
        self.log(f"[gnirehtet] {text}")

    def start(self) -> None:
        binary = gnirehtet_binary()
        if binary is None:
            raise RuntimeError("未找到内置的 gnirehtet 程序")
        # `gnirehtet run` = install apk if needed + start client + relay server.
        cmd = [str(binary), "run", self.serial]
        if self.port:
            cmd += ["-p", str(self.port)]
        try:
            self.proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=self._env(),
            )
        except OSError as exc:
            raise RuntimeError(f"无法启动 gnirehtet：{exc}") from exc
        self._stopped = False
        self._reader = threading.Thread(
            target=self._pump, name="tabbridge-gnirehtet", daemon=True
        )
        self._reader.start()
        time.sleep(1.2)
        if self.proc.poll() is not None:
            raise RuntimeError(
                f"gnirehtet 启动后立即退出（退出码 {self.proc.returncode}），"
                "请查看上方日志"
            )
        self.log(
            "USB 网络共享已启动（Gnirehtet）：平板将通过电脑网络上网"
        )

    def _pump(self) -> None:
        proc = self.proc
        if proc is None or proc.stdout is None:
            return
        try:
            for line in proc.stdout:
                self._emit_filtered(line.rstrip("\n"))
        except (OSError, ValueError):
            pass

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def stop(self, timeout: float = 6.0) -> None:
        self._stopped = True
        proc = self.proc
        if proc is None:
            return
        if proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
        self.proc = None
        # Make sure the Android client/VPN is really stopped even if the
        # process was killed or crashed.
        binary = gnirehtet_binary()
        if binary is not None and self.serial:
            try:
                subprocess.run(
                    [str(binary), "stop", self.serial],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=8.0,
                    check=False,
                    env=self._env(),
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
        self.log("USB 网络共享已停止（已清理平板的 Gnirehtet VPN）")
