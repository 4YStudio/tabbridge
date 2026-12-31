"""mDNS discovery for ADB wireless debugging services.

``adb mdns services`` relies on the adb server's own mDNS backend and often
returns nothing on Linux (e.g. Debian's adb 34 without mdns support, or when
mdnsd/avahi integration is missing) even though the tablet is advertising
services.  This module discovers the standard services directly:

* ``_adb-tls-pairing._tcp``  – pairing port (shown while "pair with code" is open)
* ``_adb-tls-connect._tcp``  – wireless debugging connection port

Strategy: send a raw multicast DNS query (no third-party dependency), fall back
to ``avahi-browse`` if available, then to ``adb mdns services``.
"""

from __future__ import annotations

import os
import re
import socket
import struct
import subprocess
import threading
import time
from typing import Any

SERVICE_TYPES = {
    "_adb-tls-pairing._tcp": "pairing",
    "_adb-tls-connect._tcp": "connect",
}

_MDNS_ADDR = ("224.0.0.251", 5353)
_IPPORT_RE = re.compile(r"^(?:\[[0-9a-fA-F:]+\]|[0-9a-fA-F:.]+):\d+$")


# --------------------------------------------------------------------------- #
# Raw DNS / mDNS packet parsing
# --------------------------------------------------------------------------- #

def _encode_name(name: str) -> bytes:
    out = bytearray()
    for label in name.strip(".").split("."):
        if not label:
            continue
        raw = label.encode("utf-8")
        out.append(len(raw))
        out += raw
    out.append(0)
    return bytes(out)


def _parse_name(data: bytes, offset: int, depth: int = 0) -> tuple[str, int]:
    labels: list[str] = []
    end = offset
    jumped = False
    while offset < len(data):
        length = data[offset]
        if length == 0:
            offset += 1
            if not jumped:
                end = offset
            break
        if (length & 0xC0) == 0xC0:
            if offset + 1 >= len(data):
                break
            pointer = ((length & 0x3F) << 8) | data[offset + 1]
            if depth > 8:
                break
            if not jumped:
                end = offset + 2
                jumped = True
            sub, _ = _parse_name(data, pointer, depth + 1)
            if sub:
                labels.append(sub)
            break
        offset += 1
        label = data[offset:offset + length]
        labels.append(label.decode("utf-8", "replace"))
        offset += length
        if not jumped:
            end = offset
    return ".".join(labels), end


def _parse_txt(rdata: bytes) -> dict[str, str]:
    out: dict[str, str] = {}
    pos = 0
    while pos < len(rdata):
        length = rdata[pos]
        pos += 1
        item = rdata[pos:pos + length].decode("utf-8", "replace")
        pos += length
        if "=" in item:
            key, value = item.split("=", 1)
            out[key] = value
        elif item:
            out[item] = ""
    return out


def _parse_response(data: bytes, found: dict[str, Any]) -> None:
    if len(data) < 12:
        return
    flags, qdcount, ancount, nscount, arcount = struct.unpack("!HHHHH", data[2:12])
    if not (flags & 0x8000):  # not a response
        return
    offset = 12
    for _ in range(qdcount):
        _, offset = _parse_name(data, offset)
        offset += 4
    for _ in range(ancount + nscount + arcount):
        if offset >= len(data):
            break
        name, offset = _parse_name(data, offset)
        if offset + 10 > len(data):
            break
        rtype, rclass, _ttl, rdlength = struct.unpack("!HHIH", data[offset:offset + 10])
        offset += 10
        rdata_off = offset
        rdata_end = offset + rdlength
        if rdata_end > len(data):
            break
        lower = name.lower()
        if rtype == 12:  # PTR
            target, _ = _parse_name(data, rdata_off)
            if any(t in lower for t in SERVICE_TYPES):
                kind = "pairing" if "pairing" in lower else "connect"
                instance_full = target.rstrip(".")
                found["instances"].setdefault(instance_full.lower(), {
                    "type": kind,
                    "fqdn": instance_full.lower(),
                    "instance": _instance_of(instance_full),
                })
        elif rtype == 33:  # SRV
            if rdlength >= 6:
                _prio, _weight, port = struct.unpack("!HHH", data[rdata_off:rdata_off + 6])
                target, _ = _parse_name(data, rdata_off + 6)
                key = lower
                entry = found["instances"].setdefault(key, {
                    "type": "pairing" if "pairing" in key else "connect",
                    "fqdn": key,
                    "instance": _instance_of(name),
                })
                entry["port"] = port
                entry["host"] = target.rstrip(".")
        elif rtype == 16:  # TXT
            txt = _parse_txt(data[rdata_off:rdata_end])
            entry = found["instances"].setdefault(lower, {
                "type": "pairing" if "pairing" in lower else "connect",
                "fqdn": lower,
                "instance": _instance_of(name),
            })
            entry["txt"] = txt
        elif rtype == 1 and rdlength == 4:  # A
            ip = socket.inet_ntoa(data[rdata_off:rdata_off + 4])
            found["hosts"][lower] = ip
        offset = rdata_end


def _instance_of(fqdn: str) -> str:
    name = fqdn.rstrip(".")
    for suffix in ("._adb-tls-pairing._tcp.local", "._adb-tls-connect._tcp.local"):
        low = name.lower()
        if low.endswith(suffix):
            return name[: -len(suffix)]
    # adb mdns output may give "instance_service._tcp."; strip at first dot
    for marker in ("._adb-tls-", "._tcp"):
        idx = name.find(marker)
        if idx > 0:
            return name[:idx]
    return name


def _query_packet(stype: str) -> bytes:
    header = struct.pack("!HHHHHH", 0, 0, 1, 0, 0, 0)
    question = _encode_name(stype + ".local") + struct.pack("!HH", 12, 1)  # PTR IN
    return header + question


def _raw_query(types: list[str], timeout: float = 0.7) -> dict[str, Any]:
    """Send one legacy-unicast DNS query per service type and collect replies.

    Queries come from an ephemeral port, to which mDNS responders reply
    unicast (this works with Android's mdnsresponder; port-5353 multicast
    queries can be swallowed by the local avahi daemon).
    """
    found: dict[str, Any] = {"instances": {}, "hosts": {}}
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    except OSError:
        return found
    try:
        sock.bind(("", 0))
        sock.settimeout(0.08)
        start = time.monotonic()
        deadline = start + timeout
        resent = False
        for stype in types:
            try:
                sock.sendto(_query_packet(stype), _MDNS_ADDR)
            except OSError:
                pass
        while time.monotonic() < deadline:
            if not resent and time.monotonic() - start >= min(0.3, timeout / 2):
                resent = True
                for stype in types:
                    try:
                        sock.sendto(_query_packet(stype), _MDNS_ADDR)
                    except OSError:
                        pass
            try:
                data, _addr = sock.recvfrom(9000)
            except socket.timeout:
                continue
            except OSError:
                break
            _parse_response(data, found)
    except OSError:
        pass
    finally:
        try:
            sock.close()
        except OSError:
            pass
    return found


def _assemble(found: dict[str, Any]) -> list[dict]:
    out: list[dict] = []
    for entry in found["instances"].values():
        port = entry.get("port")
        ip = found["hosts"].get((entry.get("host") or "").lower())
        if not port or not ip:
            continue
        out.append({
            "type": entry["type"],
            "instance": entry["instance"],
            "host": entry.get("host", ""),
            "ip": ip,
            "port": int(port),
            "address": f"{ip}:{port}",
            "txt": entry.get("txt", {}),
            "source": "mdns",
        })
    return out


# --------------------------------------------------------------------------- #
# avahi-browse / adb mdns fallbacks
# --------------------------------------------------------------------------- #

def _unescape_avahi(text: str) -> str:
    def repl(match: re.Match) -> str:
        try:
            return chr(int(match.group(1), 10))
        except ValueError:
            return match.group(0)

    return re.sub(r"\\(\d{3})", repl, text)


def _parse_avahi_output(text: str) -> list[dict]:
    services: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for line in text.splitlines():
        if not line.startswith("="):
            continue
        # =;iface;proto;instance;type;domain;host;address;port;txt
        parts = line.split(";", 9)
        if len(parts) < 9:
            continue
        proto = parts[2]
        if proto != "IPv4":
            continue
        instance = _unescape_avahi(parts[3])
        stype = parts[4]
        kind = SERVICE_TYPES.get(stype)
        if kind is None:
            continue
        host = parts[6]
        ip = parts[7]
        try:
            port = int(parts[8])
        except ValueError:
            continue
        if not ip or not port:
            continue
        key = (kind, f"{ip}:{port}")
        if key in seen:
            continue
        seen.add(key)
        txt_raw = parts[9] if len(parts) > 9 else ""
        txt: dict[str, str] = {}
        for match in re.finditer(r'"([^"]*)"', txt_raw):
            item = match.group(1)
            if "=" in item:
                k, v = item.split("=", 1)
                txt[k] = v
        services.append({
            "type": kind,
            "instance": instance,
            "host": host,
            "ip": ip,
            "port": port,
            "address": f"{ip}:{port}",
            "txt": txt,
            "source": "avahi",
        })
    return services


def _avahi_discover(timeout: float = 0.8) -> list[dict]:
    """Run avahi-browse for each service type (only one type per invocation)."""
    outputs: list[str] = []
    procs: list[subprocess.Popen] = []

    def _reader(proc: subprocess.Popen) -> None:
        try:
            for line in proc.stdout:
                if line.startswith("="):
                    outputs.append(line)
        except Exception:
            pass

    readers: list[threading.Thread] = []
    for stype in SERVICE_TYPES:
        try:
            proc = subprocess.Popen(
                ["avahi-browse", "-rpt", stype],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                bufsize=1,
            )
        except OSError:
            continue
        procs.append(proc)
        thread = threading.Thread(target=_reader, args=(proc,), daemon=True)
        thread.start()
        readers.append(thread)
    if not procs:
        return []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(0.05)
    for proc in procs:
        if proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
    for proc, thread in zip(procs, readers):
        thread.join(timeout=0.4)
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.wait(timeout=0.4)
        except Exception:
            pass
    return _parse_avahi_output("\n".join(outputs))


def _parse_adb_mdns_detail(text: str) -> list[dict]:
    services: list[dict] = []
    for line in text.splitlines():
        low = line.lower()
        if "_adb-tls-pairing._tcp" in low:
            kind = "pairing"
        elif "_adb-tls-connect._tcp" in low:
            kind = "connect"
        else:
            continue
        tokens = line.split()
        addr = next((t for t in reversed(tokens) if _IPPORT_RE.match(t)), None)
        if not addr:
            continue
        if ":" in addr and not addr.startswith("["):
            ip, port_s = addr.rsplit(":", 1)
        else:
            continue
        first = tokens[0] if tokens else addr
        services.append({
            "type": kind,
            "instance": _instance_of(first),
            "host": "",
            "ip": ip,
            "port": int(port_s),
            "address": f"{ip}:{port_s}",
            "txt": {},
            "source": "adb",
        })
    return services


def _adb_discover(adb: str | None, timeout: float = 2.0) -> list[dict]:
    if not adb:
        return []
    try:
        proc = subprocess.run(
            [adb, "mdns", "services"], capture_output=True, text=True,
            timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    return _parse_adb_mdns_detail((proc.stdout or "") + (proc.stderr or ""))


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #

def _local_ipv4() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(0.1)
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
            return None if ip.startswith("127.") else ip
    except OSError:
        return None


def _service_score(svc: dict, local_ip: str | None) -> int:
    ip = str(svc.get("ip") or "")
    if ip.startswith("127."):
        return 100
    score = 20
    if local_ip and "." in ip and ip.rsplit(".", 1)[0] == local_ip.rsplit(".", 1)[0]:
        score = 0
    elif ip.startswith(("10.", "192.168.", "172.")):
        score = 10
    if ip.startswith("169.254.") or ":" in ip:
        score += 30
    if svc.get("source") == "mdns":
        score -= 2
    if svc.get("txt"):
        score -= 1
    if svc.get("host"):
        score -= 1
    return score


def discover_services(adb: str | None = None, timeout: float = 0.7) -> list[dict]:
    """Return discovered ADB pairing/connect services.

    Each item: ``{type, instance, host, ip, port, address, txt, source}``.
    Raw legacy-unicast DNS queries run concurrently with avahi-browse; adb
    mdns is a last resort when both found nothing.  When avahi resolves the
    same service on multiple local interfaces, the address on the LAN subnet
    is preferred.
    """
    avahi_box: dict[str, list[dict]] = {}

    def _run_avahi() -> None:
        try:
            avahi_box["services"] = _avahi_discover(timeout=min(1.6, max(0.7, timeout + 0.1)))
        except Exception:
            avahi_box["services"] = []

    avahi_thread = threading.Thread(target=_run_avahi, daemon=True)
    avahi_thread.start()

    services: list[dict] = []
    found = _raw_query(list(SERVICE_TYPES), timeout=timeout)
    services.extend(_assemble(found))

    avahi_thread.join(timeout=min(2.0, timeout + 0.9))
    services.extend(avahi_box.get("services", []))
    if not services and adb:
        services.extend(_adb_discover(adb))

    local_ip = _local_ipv4()
    # Group the same service (type + instance + port) discovered through
    # multiple resolvers/interfaces and keep the best address.
    best: dict[tuple[str, str, int], dict] = {}
    for svc in services:
        inst = (svc.get("instance") or "").strip()
        key = (svc["type"], inst.lower() if inst else svc["address"],
               int(svc.get("port") or 0))
        score = _service_score(svc, local_ip)
        if key not in best:
            best[key] = dict(svc, _score=score)
        else:
            prev = best[key]
            if score < prev["_score"]:
                merged = dict(svc)
                merged["_score"] = score
                if not merged.get("txt") and prev.get("txt"):
                    merged["txt"] = prev["txt"]
                if not merged.get("host") and prev.get("host"):
                    merged["host"] = prev["host"]
                best[key] = merged
            else:
                if not prev.get("txt") and svc.get("txt"):
                    prev["txt"] = svc["txt"]
                if not prev.get("host") and svc.get("host"):
                    prev["host"] = svc["host"]

    final: list[dict] = []
    for svc in best.values():
        svc.pop("_score", None)
        final.append(svc)
    final.sort(key=lambda s: (s["type"], s["address"], s["instance"]))
    return final


def filter_services(
    services: list[dict], kind: str | None = None, ip: str | None = None,
    instance: str | None = None,
) -> list[dict]:
    out = services
    if kind:
        out = [s for s in out if s["type"] == kind]
    if ip:
        out = [s for s in out if s["ip"] == ip]
    if instance:
        out = [s for s in out if s["instance"] == instance]
    return out


def addresses(services: list[dict], kind: str) -> list[str]:
    return [s["address"] for s in services if s["type"] == kind]
