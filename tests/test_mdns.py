"""mDNS discovery helpers (avahi/adb parsing + raw DNS response parsing)."""

import struct
import unittest

from tabbridge import mdns


class MdnsParsingTests(unittest.TestCase):
    def test_parse_avahi(self):
        text = (
            "+;wlp2s0;IPv4;adb-R58M12TEST1-3fnZS3;_adb-tls-connect._tcp;local\n"
            '=;wlp2s0;IPv4;adb-R58M12TEST1-3fnZS3;_adb-tls-connect._tcp;local;'
            'Android.local;192.168.1.50;35769;"v=1" "name=Pixel 8" "api=36"\n'
            '=;wlp2s0;IPv6;adb-R58M12TEST1-3fnZS3;_adb-tls-connect._tcp;local;'
            'Android.local;fe80::1;35769;"v=1"\n'
            '=;wlp2s0;IPv4;ADB_WIFI_abc-123;_adb-tls-pairing._tcp;local;'
            'Android.local;192.168.1.50;37123;"v=1"\n'
            '=;wlp2s0;IPv4;www\\032site;_http._tcp;local;host;10.0.0.9;80;""\n'
        )
        svcs = mdns._parse_avahi_output(text)
        self.assertEqual(len(svcs), 2)
        conn = [s for s in svcs if s["type"] == "connect"][0]
        self.assertEqual(conn["ip"], "192.168.1.50")
        self.assertEqual(conn["port"], 35769)
        self.assertEqual(conn["instance"], "adb-R58M12TEST1-3fnZS3")
        self.assertEqual(conn["txt"]["name"], "Pixel 8")
        pair = [s for s in svcs if s["type"] == "pairing"][0]
        self.assertEqual(pair["address"], "192.168.1.50:37123")
        self.assertEqual(pair["instance"], "ADB_WIFI_abc-123")

    def test_parse_adb_mdns_detail(self):
        text = (
            "List of discovered mdns services\n"
            "ADB_WIFI_xyz-999._adb-tls-pairing._tcp. 10.0.0.5:37001\n"
            "adb-ABC._adb-tls-connect._tcp. 10.0.0.5:37002\n"
        )
        svcs = mdns._parse_adb_mdns_detail(text)
        self.assertEqual([s["type"] for s in svcs], ["pairing", "connect"])
        self.assertEqual(svcs[0]["address"], "10.0.0.5:37001")
        self.assertEqual(svcs[0]["instance"], "ADB_WIFI_xyz-999")
        self.assertEqual(svcs[1]["instance"], "adb-ABC")

    def test_raw_response_assemble(self):
        # Build a minimal mDNS response with PTR + SRV + TXT + A for a
        # connect service and verify the parser reconstructs ip:port/instance.
        def name(n):
            return mdns._encode_name(n)

        fqdn = "adb-TEST-123._adb-tls-connect._tcp.local"
        host = "Android.local"

        def record(nm, rtype, rdata):
            return name(nm) + struct.pack("!HHIH", rtype, 1, 120, len(rdata)) + rdata

        srv = struct.pack("!HHH", 0, 0, 40001) + name(host)
        txt = bytes([len(b"name=TABLET")]) + b"name=TABLET"
        a = bytes([192, 168, 1, 50])
        answers = (
            record("_adb-tls-connect._tcp.local", 12, name(fqdn))
            + record(fqdn, 33, srv)
            + record(fqdn, 16, txt)
            + record(host, 1, a)
        )
        header = struct.pack("!HHHHHH", 0, 0x8400, 0, 4, 0, 0)
        found = {"instances": {}, "hosts": {}}
        mdns._parse_response(header + answers, found)
        services = mdns._assemble(found)
        self.assertEqual(len(services), 1)
        svc = services[0]
        self.assertEqual(svc["type"], "connect")
        self.assertEqual(svc["instance"], "adb-TEST-123")
        self.assertEqual(svc["address"], "192.168.1.50:40001")
        self.assertEqual(svc["txt"]["name"], "TABLET")


if __name__ == "__main__":
    unittest.main()
