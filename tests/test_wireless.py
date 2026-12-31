"""Wireless ADB helpers (mdns parsing, connect verification, USB→TCP)."""

import subprocess
import unittest
from unittest import mock

from tabbridge import adb


class WirelessTests(unittest.TestCase):
    def test_adb_devices_states(self):
        fake = subprocess.CompletedProcess(
            ["adb"], 0,
            stdout=(
                "List of devices attached\n"
                "R58M12TEST1\tdevice usb:6-1 product:Pixel 8\n"
                "10.0.0.5:5555\tdevice\n"
                "R58M123\tunauthorized usb:1-2\n"
                "OFFLINE1\toffline\n"
                "NOPERM\tno permissions (user in plugdev group); see [http://x]\n"
            ),
            stderr="",
        )
        with mock.patch.object(adb, "_run", return_value=fake):
            entries = adb.adb_devices_states("/bin/adb")
            serials = adb.list_adb_devices("/bin/adb")
        self.assertEqual(entries, [
            ("R58M12TEST1", "device"),
            ("10.0.0.5:5555", "device"),
            ("R58M123", "unauthorized"),
            ("OFFLINE1", "offline"),
            ("NOPERM", "no permissions"),
        ])
        self.assertEqual(serials, ["R58M12TEST1", "10.0.0.5:5555"])

    def test_is_wireless_serial(self):
        self.assertTrue(adb.is_wireless_serial("192.168.1.20:5555"))
        self.assertTrue(adb.is_wireless_serial("10.0.0.5:37001"))
        self.assertFalse(adb.is_wireless_serial("R58M12TEST1"))
        self.assertFalse(adb.is_wireless_serial("emulator-5554"))
        self.assertFalse(adb.is_wireless_serial("usb:1-1"))

    def test_parse_mdns_output(self):
        sample = """List of discovered mdns services
adb-ABC123._adb-tls-pairing._tcp.\t192.168.1.5:37001
adb-ABC123._adb-tls-connect._tcp.\t192.168.1.5:37002
other._http._tcp.\t192.168.1.9:8080
adb-DEF._adb-tls-connect._tcp.\t192.168.1.6:41234
"""
        pairing, connecting = adb._parse_mdns_output(sample)
        self.assertEqual(pairing, ["192.168.1.5:37001"])
        self.assertEqual(connecting, ["192.168.1.5:37002", "192.168.1.6:41234"])

    def test_mdns_services_failure(self):
        from tabbridge import mdns
        with mock.patch.object(mdns, "discover_services", return_value=[]), \
             mock.patch.object(adb, "_run", side_effect=subprocess.TimeoutExpired("adb", 3)):
            self.assertEqual(adb.mdns_services("/bin/adb"), ([], []))

    def test_classify_adb_server_threads(self):
        self.assertEqual(
            adb._classify_adb_server_threads(["adb", "device poll", "client_socket"]),
            "legacy",
        )
        self.assertEqual(
            adb._classify_adb_server_threads(["adb", "libusb hotplug", "libusb_event"]),
            "libusb",
        )
        self.assertEqual(adb._classify_adb_server_threads(["adb", "foo"]), "unknown")

    def test_adb_try_connect_success(self):
        fake = subprocess.CompletedProcess(
            ["adb"], 0, stdout="connected to 192.168.1.5:5555\n", stderr=""
        )
        with mock.patch.object(adb, "_run", return_value=fake), \
             mock.patch.object(adb, "list_adb_devices", return_value=["192.168.1.5:5555"]):
            ok, out = adb.adb_try_connect("/bin/adb", "192.168.1.5:5555")
        self.assertTrue(ok)
        self.assertIn("192.168.1.5:5555", out)

    def test_adb_try_connect_rejects_offline(self):
        fake = subprocess.CompletedProcess(
            ["adb"], 0, stdout="connected to 192.168.1.5:5555\n", stderr=""
        )
        with mock.patch.object(adb, "_run", return_value=fake), \
             mock.patch.object(adb, "list_adb_devices", return_value=[]), \
             mock.patch.object(adb.time, "sleep"):
            ok, _out = adb.adb_try_connect("/bin/adb", "192.168.1.5:5555", timeout=1)
        self.assertFalse(ok)

    def test_resolve_serial_uses_mdns_when_wireless_port_changed(self):
        import os
        import tempfile
        from tabbridge import cli
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.dict(os.environ, {"XDG_STATE_HOME": tmp}), \
             mock.patch.object(cli, "list_adb_devices", return_value=[]), \
             mock.patch.object(adb, "list_adb_devices", return_value=["10.0.0.5:40002"]), \
             mock.patch.object(
                 cli, "adb_try_connect",
                 side_effect=[(False, "Connection refused"), (True, "connected")],
             ), \
             mock.patch.object(cli, "mdns_services", return_value=([], ["10.0.0.5:40002"])), \
             mock.patch("builtins.print"):
            state = {}
            serial = cli._resolve_serial("/bin/adb", state, "10.0.0.5:40001", None)
        self.assertEqual(serial, "10.0.0.5:40002")
        self.assertEqual(state["serial"], "10.0.0.5:40002")

    def test_resolve_serial_auto_prefers_usb_and_keeps_wireless(self):
        import os
        import tempfile
        from tabbridge import cli
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.dict(os.environ, {"XDG_STATE_HOME": tmp}), \
             mock.patch.object(cli, "list_adb_devices", return_value=["R58M12TEST1", "10.0.0.5:40002"]), \
             mock.patch("builtins.print"):
            state = {"serial": "10.0.0.5:40002", "wireless_serial": "10.0.0.5:40002",
                     "prefer_usb": True}
            serial = cli._resolve_serial("/bin/adb", state, None, None)
        self.assertEqual(serial, "R58M12TEST1")
        self.assertEqual(state["serial"], "R58M12TEST1")
        self.assertEqual(state["wireless_serial"], "10.0.0.5:40002")

    def test_resolve_serial_auto_falls_back_to_wireless_when_no_usb(self):
        import os
        import tempfile
        from tabbridge import cli
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.dict(os.environ, {"XDG_STATE_HOME": tmp}), \
             mock.patch.object(cli, "list_adb_devices", return_value=[]), \
             mock.patch.object(cli, "adb_try_connect", return_value=(True, "connected")), \
             mock.patch.object(adb, "list_adb_devices", return_value=["10.0.0.5:40002"]), \
             mock.patch.object(cli, "mdns_services", return_value=([], [])), \
             mock.patch("builtins.print"):
            state = {"serial": "R58M12TEST1", "wireless_serial": "10.0.0.5:40002",
                     "prefer_usb": True}
            serial = cli._resolve_serial("/bin/adb", state, None, None)
        self.assertEqual(serial, "10.0.0.5:40002")
        self.assertEqual(state["serial"], "10.0.0.5:40002")

    def test_resolve_serial_auto_ignores_usb_when_preference_off(self):
        import os
        import tempfile
        from tabbridge import cli
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.dict(os.environ, {"XDG_STATE_HOME": tmp}), \
             mock.patch.object(cli, "list_adb_devices", return_value=["R58M12TEST1", "10.0.0.5:40002"]), \
             mock.patch.object(adb, "list_adb_devices", return_value=["R58M12TEST1", "10.0.0.5:40002"]), \
             mock.patch("builtins.print"):
            state = {"serial": "10.0.0.5:40002", "wireless_serial": "10.0.0.5:40002",
                     "prefer_usb": False}
            serial = cli._resolve_serial("/bin/adb", state, None, None)
        self.assertEqual(serial, "10.0.0.5:40002")

    def test_enable_wireless_from_usb(self):
        tcpip = subprocess.CompletedProcess(["adb"], 0, stdout="restarting in TCP mode\n", stderr="")
        with mock.patch.object(adb, "get_usb_wlan_ip", return_value="192.168.1.9"), \
             mock.patch.object(adb, "_run", return_value=tcpip), \
             mock.patch.object(adb, "adb_try_connect", return_value=(True, "connected")), \
             mock.patch.object(adb.time, "sleep"):
            addr = adb.enable_wireless_from_usb("/bin/adb", "R58M12TEST1", port=5555, log=lambda _: None)
        self.assertEqual(addr, "192.168.1.9:5555")

    def test_enable_wireless_requires_wifi_ip(self):
        with mock.patch.object(adb, "get_usb_wlan_ip", return_value=None):
            with self.assertRaises(RuntimeError):
                adb.enable_wireless_from_usb("/bin/adb", "R58M12TEST1")


if __name__ == "__main__":
    unittest.main()
