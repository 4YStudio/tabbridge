"""Gnirehtet reverse-tethering helper (assets, log filtering, lifecycle)."""

import subprocess
import unittest
from unittest import mock

from tabbridge import tether


class TetherAssetTests(unittest.TestCase):
    def test_bundled_assets_exist(self):
        binary = tether.gnirehtet_binary()
        self.assertIsNotNone(binary)
        self.assertTrue(binary.is_file())
        self.assertTrue(tether.gnirehtet_apk().is_file())

    def test_log_filter_suppresses_connection_noise(self):
        lines = []
        t = tether.GnirehtetTether("/bin/adb", "SERIAL", log=lines.append)
        t._emit_filtered("2026-12-29 INFO Main: Starting relay server on port 31416...")
        t._emit_filtered("2026-12-29 INFO TcpConnection: 10.0.0.2:1234 -> 1.2.3.4:443 Open")
        t._emit_filtered("2026-12-29 INFO UdpConnection: 10.0.0.2:53 -> 8.8.8.8:53 Open")
        t._emit_filtered("2026-12-29 WARN Router: Dropping invalid packet")
        t._emit_filtered("2026-12-29 ERROR Main: boom")
        self.assertEqual(len(lines), 3)
        self.assertIn("Starting relay server", lines[0])
        self.assertIn("省略", lines[1])
        self.assertIn("ERROR Main: boom", lines[2])

    def test_start_stop_lifecycle(self):
        logs = []
        proc = mock.MagicMock()
        proc.poll.return_value = None
        proc.stdout = iter([])
        with mock.patch.object(tether, "gnirehtet_binary", return_value=__import__("pathlib").Path("/tmp/gnirehtet")), \
             mock.patch.object(tether, "gnirehtet_apk", return_value=__import__("pathlib").Path("/tmp/gnirehtet.apk")), \
             mock.patch.object(tether.subprocess, "Popen", return_value=proc) as popen, \
             mock.patch.object(tether.subprocess, "run") as run, \
             mock.patch.object(tether.time, "sleep"):
            t = tether.GnirehtetTether("/usr/bin/adb", "R58M12TEST1", log=logs.append)
            t.start()
            cmd = popen.call_args[0][0]
            self.assertEqual(cmd[:3], ["/tmp/gnirehtet", "run", "R58M12TEST1"])
            self.assertNotIn("-a", cmd)
            env = popen.call_args[1]["env"]
            self.assertEqual(env["GNIREHTET_APK"], "/tmp/gnirehtet.apk")
            self.assertEqual(env["ADB"], "/usr/bin/adb")
            from pathlib import Path as _P

            adb_dir = str(_P("/usr/bin/adb").resolve().parent)
            self.assertTrue(env["PATH"].startswith(adb_dir), env["PATH"])
            t.stop()
        proc.terminate.assert_called_once()
        run.assert_called_once()
        args = run.call_args[0][0]
        self.assertEqual(args[:3], ["/tmp/gnirehtet", "stop", "R58M12TEST1"])
        self.assertTrue(any("USB 网络共享已启动" in l for l in logs))

    def test_profile_tether_flag(self):
        from tabbridge.profile import normalize_profile, profile_summary

        self.assertFalse(normalize_profile(None)["tether"])
        p = normalize_profile({"tether": 1, "audio": False, "mount": False})
        self.assertTrue(p["tether"])
        self.assertIn("网络共享：开", profile_summary(p))


if __name__ == "__main__":
    unittest.main()
