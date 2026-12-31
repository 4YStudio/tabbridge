"""JSON API actions used by the Tauri tray client."""

import json
import os
import tempfile
import time
import unittest
from unittest import mock

from tabbridge import api


PAIR_SVC = {
    "type": "pairing", "instance": "ADB_WIFI_abc-123", "host": "Android.local",
    "ip": "10.0.0.5", "port": 37001, "address": "10.0.0.5:37001",
    "txt": {}, "source": "mdns",
}
CONN_SVC = {
    "type": "connect", "instance": "adb-XYZ", "host": "Android.local",
    "ip": "10.0.0.5", "port": 37002, "address": "10.0.0.5:37002",
    "txt": {}, "source": "mdns",
}


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_save_config(self):
        res = api._save_config({
            "profile": {"toggle_key": "KEY_F12", "audio": False},
            "serial": "10.0.0.5:37002",
            "verbose": True,
        })
        self.assertTrue(res["ok"])
        self.assertEqual(res["profile"]["toggle_key"], "KEY_F12")
        self.assertEqual(res["saved_serial"], "10.0.0.5:37002")
        self.assertTrue(res["verbose"])
        res2 = api._save_config({"profile": {"toggle_key": "NOT_A_KEY"}, "serial": ""})
        self.assertEqual(res2["profile"]["toggle_key"], "KEY_INSERT")
        self.assertTrue(res2["warnings"])
        self.assertEqual(res2["saved_serial"], "10.0.0.5:37002")

    def test_save_config_prefer_usb_and_wireless_serial(self):
        res = api._save_config({
            "profile": {}, "serial": "10.0.0.5:40002", "prefer_usb": False, "verbose": False,
        })
        self.assertFalse(res["prefer_usb"])
        self.assertEqual(res["wireless_serial"], "10.0.0.5:40002")
        info = api._info({})
        self.assertFalse(info["prefer_usb"])
        self.assertEqual(info["wireless_serial"], "10.0.0.5:40002")
        res2 = api._save_config({"profile": {}, "serial": "R58M12TEST1", "prefer_usb": True})
        self.assertTrue(res2["prefer_usb"])
        self.assertEqual(res2["wireless_serial"], "10.0.0.5:40002")
        self.assertEqual(res2["saved_serial"], "R58M12TEST1")

    def test_pair_auto_discovers_service_and_connect_port(self):
        with mock.patch.object(api, "_discover", return_value=[PAIR_SVC, CONN_SVC]), \
             mock.patch.object(api, "adb_pair", return_value=(True, "Successfully paired")) as pair, \
             mock.patch.object(api, "adb_try_connect", return_value=(True, "connected")) as conn:
            res = api._pair({"code": "123456"})
        self.assertTrue(res["ok"])
        self.assertEqual(res["address"], "10.0.0.5:37002")
        pair.assert_called_once_with(api.find_adb(), "10.0.0.5:37001", "123456")
        conn.assert_called_once()
        self.assertTrue(any("自动发现配对服务" in l for l in res["log"]))

    def test_connect_auto_discovers_when_address_empty(self):
        with mock.patch.object(api, "_discover", return_value=[CONN_SVC]), \
             mock.patch.object(api, "adb_try_connect", return_value=(True, "connected")):
            res = api._connect({"address": ""})
        self.assertTrue(res["ok"])
        self.assertEqual(res["address"], "10.0.0.5:37002")
        self.assertTrue(any("自动发现连接服务" in l for l in res["log"]))

    def test_qr_session_waiting_and_expiry(self):
        started = api._qr_start({})
        self.assertTrue(started["qr_text"].startswith("WIFI:T:ADB;S:"))
        self.assertIn(";P:", started["qr_text"])
        self.assertIn(started["service_name"], started["qr_text"])
        with mock.patch.object(api, "_discover", return_value=[]):
            poll = api._qr_poll({})
        self.assertEqual(poll["status"], "waiting")
        # Force-expire the session file.
        session = api._qr_read()
        session["expires_at"] = time.time() - 1
        api._qr_write(session)
        self.assertEqual(api._qr_poll({})["status"], "expired")
        self.assertIsNone(api._qr_read())

    def test_qr_poll_pairs_when_service_matches(self):
        started = api._qr_start({})
        name = started["service_name"]
        svc = dict(PAIR_SVC, instance=name)
        with mock.patch.object(api, "_discover", return_value=[svc, CONN_SVC]), \
             mock.patch.object(api, "adb_pair", return_value=(True, "Successfully paired")), \
             mock.patch.object(api, "adb_try_connect", return_value=(True, "connected")):
            poll = api._qr_poll({})
        self.assertEqual(poll["status"], "connected")
        self.assertEqual(poll["address"], "10.0.0.5:37002")
        self.assertIn("Successfully paired", "".join(poll["log"]))

    def test_qr_poll_ignores_other_instance(self):
        api._qr_start({})
        with mock.patch.object(api, "_discover", return_value=[PAIR_SVC]):
            poll = api._qr_poll({})
        self.assertEqual(poll["status"], "waiting")

    def test_run_unknown_action(self):
        import io
        import sys

        buf = io.StringIO()
        old_stdin, old_stdout = sys.stdin, sys.stdout
        sys.stdin, sys.stdout = io.StringIO("{}"), buf
        try:
            api.run("nope")
        finally:
            sys.stdin, sys.stdout = old_stdin, old_stdout
        self.assertFalse(json.loads(buf.getvalue())["ok"])


if __name__ == "__main__":
    unittest.main()
