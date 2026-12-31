"""Wireless link monitor (ping parsing / warning / summary)."""

import subprocess
import unittest
from unittest import mock

from tabbridge import linkmon


class LinkMonTests(unittest.TestCase):
    def test_ping_parse(self):
        m = linkmon.WirelessLinkMonitor("10.0.0.5", log=lambda _: None)
        fake = subprocess.CompletedProcess(
            ["ping"], 0, stdout="64 bytes from 10.0.0.5: icmp_seq=1 ttl=64 time=12.3 ms\n", stderr=""
        )
        with mock.patch.object(linkmon.subprocess, "run", return_value=fake):
            self.assertAlmostEqual(m._ping_once(), 12.3)
        fake_fast = subprocess.CompletedProcess(
            ["ping"], 0, stdout="64 bytes from 10.0.0.5: icmp_seq=1 ttl=64 time<1 ms\n", stderr=""
        )
        with mock.patch.object(linkmon.subprocess, "run", return_value=fake_fast):
            self.assertAlmostEqual(m._ping_once(), 1.0)
        with mock.patch.object(linkmon.subprocess, "run", side_effect=subprocess.TimeoutExpired("ping", 2)):
            self.assertIsNone(m._ping_once())

    def test_warns_on_spike_and_rate_limits(self):
        logs = []
        m = linkmon.WirelessLinkMonitor(
            "10.0.0.5", log=logs.append, warn_rtt_ms=120, warn_window=5, warn_cooldown=60.0
        )
        for rtt in (10, 15, 12, 11, 13):
            m._record(rtt)
        self.assertEqual(logs, [])
        for rtt in (10, 300, 12, 11, 13):
            m._record(rtt)
        self.assertEqual(len(logs), 1)
        self.assertIn("警告：无线 ADB 链路质量差", logs[0])
        self.assertIn("300ms", logs[0])
        self.assertIn("USB", logs[0])
        self.assertIn("共探测 10 次", m.summary())

    def test_loss_warning(self):
        logs = []
        m = linkmon.WirelessLinkMonitor(
            "10.0.0.5", log=logs.append, warn_rtt_ms=500, warn_window=5, warn_cooldown=0.0
        )
        for _ in range(5):
            m._record(None)
        self.assertEqual(len(logs), 1)
        self.assertIn("丢包 5 次", logs[0])


if __name__ == "__main__":
    unittest.main()
