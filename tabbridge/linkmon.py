"""Wireless ADB link-quality monitor.

Periodically pings the tablet's IP while the bridge runs over a wireless ADB
serial and logs a warning when the Wi-Fi link shows large latency spikes or
packet loss (the usual cause of pointer freezes/jumps over wireless).  Purely
diagnostic: it does not change forwarding behaviour.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import threading
import time
from typing import Callable

_TIME_RE = re.compile(r"time[=<]([\d.]+)\s*ms")


class WirelessLinkMonitor:
    def __init__(
        self,
        host: str,
        log: Callable[[str], None] = print,
        interval: float = 1.0,
        warn_rtt_ms: float = 120.0,
        warn_window: int = 20,
        warn_cooldown: float = 30.0,
    ) -> None:
        self.host = host
        self.log = log
        self.interval = max(0.3, float(interval))
        self.warn_rtt_ms = warn_rtt_ms
        self.warn_window = warn_window
        self.warn_cooldown = warn_cooldown
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._ping = shutil.which("ping")
        self._lock = threading.Lock()
        self.samples: list[float | None] = []   # recent RTTs (None = lost)
        self.total = 0
        self.lost = 0
        self.max_rtt = 0.0
        self._last_warn = 0.0
        self._last_warn_total = 0

    def start(self) -> None:
        if not self._ping:
            return
        self._thread = threading.Thread(
            target=self._run, name="tabbridge-linkmon", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.5)
        self._thread = None

    def _ping_once(self) -> float | None:
        try:
            r = subprocess.run(
                [self._ping, "-n", "-c", "1", "-W", "1", self.host],
                capture_output=True, text=True, timeout=2.0, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if r.returncode != 0:
            return None
        m = _TIME_RE.search(r.stdout or "")
        if not m:
            return None
        try:
            return float(m.group(1))
        except ValueError:
            return None

    def _record(self, rtt: float | None) -> None:
        now = time.monotonic()
        with self._lock:
            self.total += 1
            if rtt is None:
                self.lost += 1
            else:
                self.max_rtt = max(self.max_rtt, rtt)
            self.samples.append(rtt)
            if len(self.samples) > self.warn_window:
                del self.samples[: len(self.samples) - self.warn_window]
            if len(self.samples) < min(5, self.warn_window):
                return
            if now - self._last_warn < self.warn_cooldown:
                return
            vals = [s for s in self.samples if s is not None]
            losses = len(self.samples) - len(vals)
            worst = max(vals) if vals else 0.0
            avg = sum(vals) / len(vals) if vals else 0.0
            if worst < self.warn_rtt_ms and losses < 2:
                return
            self._last_warn = now
            self._last_warn_total = self.total
            self.log(
                f"警告：无线 ADB 链路质量差：最近 {len(self.samples)} 次 ping "
                f"最大 {worst:.0f}ms / 平均 {avg:.0f}ms / 丢包 {losses} 次"
                "（Wi-Fi 延迟抖动会导致鼠标卡顿或连接断开；改用 USB 有线可避免）"
            )

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            rtt = self._ping_once()
            self._record(rtt)

    def summary(self) -> str:
        with self._lock:
            vals = [s for s in self.samples if s is not None]
            recent = (
                f"最近窗口平均 {sum(vals)/len(vals):.0f}ms 最大 {max(vals):.0f}ms"
                if vals else "无成功样本"
            )
            return (
                f"无线链路统计：共探测 {self.total} 次，丢包 {self.lost} 次，"
                f"最大 RTT {self.max_rtt:.0f}ms；{recent}"
            )
