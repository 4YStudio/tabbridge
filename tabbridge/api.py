"""Machine-readable JSON API for GUI clients (Tauri tray app).

Usage: ``python3 -m tabbridge api <action>`` with a JSON request on stdin.
Every action prints exactly one JSON object on stdout.
"""

from __future__ import annotations

import json
import os
import secrets
import string
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import __version__
from .adb import (
    adb_devices_states,
    adb_pair,
    adb_try_connect,
    enable_wireless_from_usb,
    find_adb,
    get_usb_wlan_ip,
    is_wireless_serial,
    list_adb_devices,
    prefer_libusb_backend,
)
from .cursor import list_monitors
from .keymap import KEY_NAME_TO_CODE
from .mdns import addresses, discover_services, filter_services
from .profile import normalize_profile
from .state import (
    load_state,
    recover_wireless_serial_from_log,
    save_state,
    state_path,
)


def _adb_or_error():
    try:
        return find_adb(), None
    except RuntimeError as exc:
        return None, str(exc)


def _scan_usb_adb_interfaces() -> list[dict]:
    """Detect physically attached USB ADB interfaces from sysfs.

    Useful when the adb server's libusb hotplug missed a newly plugged device:
    we can tell the UI "a USB ADB device is present but ADB has not picked it
    up yet" and offer a one-click ADB server rescan.
    """
    found: list[dict] = []
    seen: set[str] = set()
    base = Path("/sys/bus/usb/devices")
    try:
        entries = list(base.glob("*:*"))
    except OSError:
        return found
    for iface in entries:
        try:
            cls = (iface / "bInterfaceClass").read_text().strip().lower()
            sub = (iface / "bInterfaceSubClass").read_text().strip().lower()
        except OSError:
            continue
        if cls not in ("ff", "0xff") or sub not in ("42", "0x42"):
            continue
        parent = iface.parent / iface.name.split(":", 1)[0]
        try:
            serial = (parent / "serial").read_text().strip()
        except OSError:
            serial = ""
        try:
            product = (parent / "product").read_text().strip()
        except OSError:
            product = ""
        key = serial or str(parent)
        if key in seen:
            continue
        seen.add(key)
        found.append({"serial": serial, "product": product})
    return found


def _discover(adb: str | None) -> list[dict]:
    try:
        return discover_services(adb)
    except Exception:
        return []


def _list_sinks() -> list[str]:
    try:
        out = subprocess.run(
            ["pactl", "list", "short", "sinks"],
            capture_output=True, text=True, timeout=2, check=False,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    sinks: list[str] = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            sinks.append(parts[1])
    return sinks


def _info(_payload: dict) -> dict:
    state = load_state()
    adb, adb_error = _adb_or_error()
    devices: list[dict] = []
    pending_devices: list[dict] = []
    services: list[dict] = []
    usb_ip: str | None = None
    if adb:
        try:
            states = adb_devices_states(adb)
            devices = [
                {"serial": s, "wireless": is_wireless_serial(s), "state": st}
                for s, st in states if st == "device"
            ]
            pending_devices = [
                {"serial": s, "state": st}
                for s, st in states if st != "device"
            ]
        except RuntimeError as exc:
            adb_error = str(exc)
        services = _discover(adb)
        usb = [d["serial"] for d in devices if not d["wireless"]]
        if len(usb) == 1:
            usb_ip = get_usb_wlan_ip(adb, usb[0])

    remembered = str(state.get("serial") or "")
    profile = normalize_profile(state.get("wizard_profile"))
    return {
        "ok": True,
        "version": __version__,
        "adb": adb,
        "adb_error": adb_error,
        "devices": devices,
        "pending_devices": pending_devices,
        "usb_adb_interfaces": _scan_usb_adb_interfaces(),
        "services": services,
        "mdns": {
            "pairing": addresses(services, "pairing"),
            "connecting": addresses(services, "connect"),
        },
        "usb_ip": usb_ip,
        "saved_serial": remembered,
        "saved_host": remembered.rsplit(":", 1)[0] if is_wireless_serial(remembered) else "",
        "wireless_serial": str(state.get("wireless_serial") or "")
        or (recover_wireless_serial_from_log() or ""),
        "prefer_usb": bool(state.get("prefer_usb", True)),
        "profile": profile,
        "verbose": bool(state.get("verbose")),
        "sinks": _list_sinks(),
        "monitors": [{"name": m.name, "label": str(m)} for m in list_monitors()],
        "toggle_keys": sorted(KEY_NAME_TO_CODE.keys()),
        "warnings": [],
    }


def _discover_action(_payload: dict) -> dict:
    adb, error = _adb_or_error()
    if not adb:
        return {"ok": False, "message": error, "services": []}
    services = _discover(adb)
    return {
        "ok": True,
        "services": services,
        "pairing": filter_services(services, "pairing"),
        "connecting": filter_services(services, "connect"),
        "mdns": {
            "pairing": addresses(services, "pairing"),
            "connecting": addresses(services, "connect"),
        },
    }


def _restart_adb(_payload: dict) -> dict:
    adb, error = _adb_or_error()
    if not adb:
        return {"ok": False, "message": error}
    env = dict(os.environ)
    env["ADB_LIBUSB"] = "1"
    logs: list[str] = []
    try:
        subprocess.run(
            [adb, "kill-server"], env=env, capture_output=True, text=True,
            timeout=10.0, check=False,
        )
        r = subprocess.run(
            [adb, "start-server"], env=env, capture_output=True, text=True,
            timeout=15.0, check=False,
        )
        for text in (r.stdout, r.stderr):
            if text and text.strip():
                logs.append(text.strip())
        time.sleep(1.0)
        states = adb_devices_states(adb)
        return {
            "ok": True,
            "message": "ADB 服务已重启并重新扫描 USB 设备",
            "devices": [
                {"serial": s, "wireless": is_wireless_serial(s), "state": st}
                for s, st in states
            ],
            "log": logs,
        }
    except (OSError, subprocess.TimeoutExpired, RuntimeError) as exc:
        return {"ok": False, "message": f"重启 ADB 服务失败：{exc}", "log": logs}


def _save_config(payload: dict) -> dict:
    warnings: list[str] = []
    raw = payload.get("profile")
    if not isinstance(raw, dict):
        raw = {}
    key = str(raw.get("toggle_key") or "KEY_INSERT")
    if key not in KEY_NAME_TO_CODE:
        warnings.append(f"未知按键名 {key}，已改为 KEY_INSERT。")
    profile = normalize_profile(raw)
    state = load_state()
    state["wizard_profile"] = profile
    serial = str(payload.get("serial") or "").strip()
    if serial:
        state["serial"] = serial
        if is_wireless_serial(serial):
            state["wireless_serial"] = serial
    if "prefer_usb" in payload:
        state["prefer_usb"] = bool(payload.get("prefer_usb"))
    state["verbose"] = bool(payload.get("verbose"))
    save_state(state)
    return {
        "ok": True,
        "profile": profile,
        "serial": str(state.get("serial") or ""),
        "saved_serial": str(state.get("serial") or ""),
        "wireless_serial": str(state.get("wireless_serial") or ""),
        "prefer_usb": bool(state.get("prefer_usb", True)),
        "verbose": bool(state.get("verbose")),
        "warnings": warnings,
    }


def _remember_serial(address: str) -> None:
    state = load_state()
    state["serial"] = address
    if is_wireless_serial(address):
        state["wireless_serial"] = address
    save_state(state)


def _find_connect_address(
    adb: str, ip: str, log, explicit: str = "",
) -> str | None:
    """Find the `_adb-tls-connect._tcp` endpoint for `ip` (polling briefly)."""
    if explicit:
        return explicit if ":" in explicit else f"{ip}:{explicit}"
    for attempt in range(6):
        services = _discover(adb)
        found = filter_services(services, "connect", ip=ip)
        if found:
            log(f"自动发现连接服务：{found[0]['address']}")
            return found[0]["address"]
        if attempt < 5:
            time.sleep(0.7)
    state = load_state()
    saved = str(state.get("serial") or "")
    if is_wireless_serial(saved) and saved.rsplit(":", 1)[0] == ip:
        log(f"回退到记住的连接地址：{saved}")
        return saved
    return None


def _pair(payload: dict) -> dict:
    log: list[str] = []
    note = lambda text: log.append(str(text))  # noqa: E731
    adb, error = _adb_or_error()
    if not adb:
        return {"ok": False, "message": error, "log": log}

    ip = str(payload.get("ip") or "").strip()
    pair_port = str(payload.get("pair_port") or "").strip()
    code = str(payload.get("code") or "").strip()
    connect_port = str(payload.get("connect_port") or "").strip()

    services: list[dict] = []
    if not ip or not pair_port:
        services = _discover(adb)
        pairing_services = filter_services(services, "pairing", ip=ip or None)
        if pairing_services:
            svc = pairing_services[0]
            if not ip:
                ip = svc["ip"]
                note(f"自动发现配对服务：{svc['address']}（{svc['instance']}）")
            if not pair_port:
                pair_port = str(svc["port"])
        elif not ip:
            # Some networks only expose the connect service first; surface its IP.
            conn_services = filter_services(services, "connect")
            if conn_services:
                ip = conn_services[0]["ip"]
                note(f"从连接服务推断平板 IP：{ip}")

    try:
        if not ip:
            raise RuntimeError(
                "没有自动发现配对服务。请确认：平板和电脑在同一局域网，平板已打开"
                "“无线调试 → 使用配对码配对设备”弹窗（保持打开），或展开“手动填写”"
                "输入平板显示的 IP 和端口"
            )
        if not pair_port:
            raise RuntimeError(
                "没有自动发现配对服务。请先在平板打开“无线调试 → 使用配对码配对设备”"
                "并保持弹窗打开；如果网络屏蔽了 mDNS，请展开“手动填写 IP / 端口”"
                "输入平板弹窗里显示的 IP、配对端口和配对码"
            )
        if not code:
            raise RuntimeError("需要配对码（平板弹窗里的 6 位数字）")

        pair_addr = f"{ip}:{pair_port}"
        note(f"正在配对 {pair_addr} …")
        ok, out = adb_pair(adb, pair_addr, code)
        if out:
            note(out)
        if not ok:
            raise RuntimeError(
                "配对失败：请确认配对码正确且平板弹窗还没有关闭；"
                f"若配对端口已变化，请关闭并重新打开平板的配对弹窗（当前 {pair_addr}）"
            )
        note("配对成功，正在查找无线调试连接端口…")

        connect_addr = _find_connect_address(adb, ip, note, connect_port)
        if not connect_addr:
            return {
                "ok": True,
                "paired_only": True,
                "message": "配对成功，但没有自动发现连接端口。请到平板“无线调试”主页面查看"
                           "“IP 地址和端口”，再用“连接无线设备…”填写该端口连接。",
                "address": "",
                "ip": ip,
                "log": log,
            }

        note(f"正在连接 {connect_addr} …")
        ok, out = adb_try_connect(adb, connect_addr, timeout=8.0)
        if not ok:
            raise RuntimeError(
                f"已配对，但连接 {connect_addr} 失败：{out or '未知错误'}。"
                "请确认平板与电脑在同一局域网，且无线调试仍处于开启状态"
            )
        _remember_serial(connect_addr)
        return {"ok": True, "message": "配对并连接成功", "address": connect_addr, "log": log}
    except RuntimeError as exc:
        return {"ok": False, "message": str(exc), "log": log}


def _connect(payload: dict) -> dict:
    log: list[str] = []
    note = lambda text: log.append(str(text))  # noqa: E731
    adb, error = _adb_or_error()
    if not adb:
        return {"ok": False, "message": error, "log": log}
    address = str(payload.get("address") or "").strip()
    try:
        if not address:
            services = _discover(adb)
            found = filter_services(services, "connect")
            if found:
                address = found[0]["address"]
                note(f"自动发现连接服务：{address}（{found[0]['instance']}）")
        if address and ":" not in address:
            services = _discover(adb)
            found = filter_services(services, "connect", ip=address)
            if found:
                address = found[0]["address"]
                note(f"mDNS 发现该 IP 的连接地址：{address}")
            else:
                connect_services = filter_services(services, "connect")
                if len(connect_services) == 1:
                    address = connect_services[0]["address"]
                    note(f"mDNS 发现连接地址：{address}")
                else:
                    raise RuntimeError(
                        "地址需要带端口，例如 192.168.1.20:37001，"
                        "或留空自动使用 mDNS 发现的连接服务"
                    )
        if not address:
            raise RuntimeError(
                "没有发现无线调试连接服务。请确认平板已开启“无线调试”，"
                "或在下方手动填写平板“无线调试”主页面显示的 IP:端口"
            )
        note(f"正在连接 {address} …")
        ok, out = adb_try_connect(adb, address, timeout=8.0)
        if not ok:
            raise RuntimeError(
                f"连接 {address} 失败：{out or '未知错误'}。请确认平板与电脑在同一局域网、"
                "无线调试已开启，并填写主页面上的连接端口"
            )
        _remember_serial(address)
        return {"ok": True, "message": "已连接无线设备", "address": address, "log": log}
    except RuntimeError as exc:
        return {"ok": False, "message": str(exc), "log": log}


def _wifi(payload: dict) -> dict:
    log: list[str] = []
    note = lambda text: log.append(str(text))  # noqa: E731
    adb, error = _adb_or_error()
    if not adb:
        return {"ok": False, "message": error, "log": log}
    serial = str(payload.get("serial") or "").strip()
    try:
        port = int(payload.get("port") or 5555)
    except (TypeError, ValueError):
        port = 5555
    try:
        serials = list_adb_devices(adb)
        usb = [s for s in serials if not is_wireless_serial(s)]
        if not serial:
            if len(usb) == 1:
                serial = usb[0]
            elif not usb:
                raise RuntimeError(
                    "未找到 USB 连接的 ADB 设备：请先用 USB 线连接平板并允许 USB 调试"
                )
            else:
                raise RuntimeError("连接了多个 USB 设备，请先选择设备：" + ", ".join(usb))
        elif serial not in usb:
            raise RuntimeError(f"{serial} 不是当前已连接的 USB 设备")
        address = enable_wireless_from_usb(adb, serial, port=port, log=note)
        _remember_serial(address)
        return {"ok": True, "message": "已从 USB 切换到无线连接", "address": address, "log": log}
    except (RuntimeError, ValueError) as exc:
        return {"ok": False, "message": str(exc), "log": log}


def _disconnect(payload: dict) -> dict:
    log: list[str] = []
    adb, error = _adb_or_error()
    if not adb:
        return {"ok": False, "message": error, "log": log}
    address = str(payload.get("address") or "").strip()
    cmd = [adb, "disconnect"]
    if address:
        cmd.append(address)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=12, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "message": str(exc), "log": log}
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    if out:
        log.append(out)
    if r.returncode != 0:
        return {"ok": False, "message": out or "adb disconnect 失败", "log": log}
    return {"ok": True, "message": f"已断开：{address or '全部无线设备'}",
            "address": address, "log": log}


# --------------------------------------------------------------------------- #
# QR code pairing (Android 11+ "Pair device with QR code")
# --------------------------------------------------------------------------- #

_QR_ALPHABET = string.ascii_letters + string.digits


def _qr_session_path() -> Path:
    return state_path().parent / "qr_session.json"


def _qr_write(session: dict) -> None:
    path = _qr_session_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(session, ensure_ascii=False), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _qr_read() -> dict | None:
    path = _qr_session_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _qr_clear() -> None:
    try:
        _qr_session_path().unlink(missing_ok=True)
    except OSError:
        pass


def _qr_start(_payload: dict) -> dict:
    rand = lambda n: "".join(secrets.choice(_QR_ALPHABET) for _ in range(n))  # noqa: E731
    # Match Android Studio's QR pairing: service "studio-<10>", 10-digit password.
    name = f"studio-{rand(10)}"
    password = "".join(secrets.choice(string.digits) for _ in range(10))
    expires_in = 180
    _qr_write({
        "name": name,
        "password": password,
        "created": time.time(),
        "expires_at": time.time() + expires_in,
    })
    qr_text = f"WIFI:T:ADB;S:{name};P:{password};;"
    return {
        "ok": True,
        "qr_text": qr_text,
        "service_name": name,
        "expires_in": expires_in,
        "message": "二维码已生成（有效期 3 分钟）",
    }


def _qr_cancel(_payload: dict) -> dict:
    _qr_clear()
    return {"ok": True, "message": "已取消扫码配对"}


def _qr_poll(_payload: dict) -> dict:
    log: list[str] = []
    note = lambda text: log.append(str(text))  # noqa: E731
    session = _qr_read()
    if not session:
        return {"ok": True, "status": "idle", "message": "请先生成二维码"}
    now = time.time()
    expires_at = float(session.get("expires_at") or 0)
    if now > expires_at:
        _qr_clear()
        return {"ok": True, "status": "expired", "message": "二维码已过期，请刷新重新生成"}
    adb, error = _adb_or_error()
    if not adb:
        return {"ok": False, "status": "failed", "message": error, "log": log}

    name = str(session.get("name") or "")
    password = str(session.get("password") or "")
    services = _discover(adb)
    pairing = filter_services(services, "pairing", instance=name)
    if not pairing:
        lower = name.lower()
        pairing = [
            s for s in filter_services(services, "pairing")
            if s["instance"].lower() == lower
            or lower in s["instance"].lower()
            or s["instance"].lower() in lower
        ]
    if not pairing:
        return {
            "ok": True,
            "status": "waiting",
            "elapsed": max(0, int(now - float(session.get("created") or now))),
            "expires_in": max(0, int(expires_at - now)),
        }

    svc = pairing[0]
    note(f"检测到手机扫码：{svc['address']}（{svc['instance']}）")
    ok = False
    last_out = ""
    for attempt in range(5):
        ok, out = adb_pair(adb, svc["address"], password)
        if out:
            note(out)
            last_out = out
        if ok:
            break
        if attempt < 4:
            time.sleep(1.0)
    if not ok:
        _qr_clear()
        return {
            "ok": False,
            "status": "failed",
            "message": "已发现手机配对服务，但配对失败：请确认手机没有关闭扫码页面，"
                       "或点击刷新二维码后重新扫描",
            "log": log,
        }
    note("配对成功，正在查找连接端口…")
    connect_addr = _find_connect_address(adb, svc["ip"], note)
    if not connect_addr:
        _qr_clear()
        return {
            "ok": True,
            "status": "paired_no_connect",
            "message": "配对成功，但没有自动发现连接端口。请查看平板“无线调试”主页面，"
                       "用“连接无线设备…”填写 IP:端口连接。",
            "address": "",
            "log": log,
        }
    note(f"正在连接 {connect_addr} …")
    ok, out = adb_try_connect(adb, connect_addr, timeout=8.0)
    if out:
        note(out)
    if not ok:
        _qr_clear()
        return {
            "ok": True,
            "status": "paired_no_connect",
            "message": f"配对成功，但连接 {connect_addr} 失败：{out or '未知错误'}",
            "address": "",
            "log": log,
        }
    _remember_serial(connect_addr)
    _qr_clear()
    return {
        "ok": True,
        "status": "connected",
        "message": "扫码配对并连接成功",
        "address": connect_addr,
        "log": log,
    }


_HANDLERS = {
    "info": _info,
    "discover": _discover_action,
    "restart-adb": _restart_adb,
    "save-config": _save_config,
    "pair": _pair,
    "connect": _connect,
    "wifi": _wifi,
    "disconnect": _disconnect,
    "qr-start": _qr_start,
    "qr-poll": _qr_poll,
    "qr-cancel": _qr_cancel,
}


def run(action: str) -> int:
    prefer_libusb_backend()
    from .logging_setup import install_global_logging, log_line
    install_global_logging([action], source="api", tee_stdout=False)
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
    except ValueError as exc:
        print(json.dumps({"ok": False, "message": f"无效的 JSON 输入：{exc}"}, ensure_ascii=False))
        return 0
    handler = _HANDLERS.get(action)
    if handler is None:
        print(json.dumps({"ok": False, "message": f"未知操作：{action}"}, ensure_ascii=False))
        return 0
    try:
        result = handler(payload)
        ok = result.get("ok", True)
        detail = result.get("message") or ""
        log_line(f"api action={action} ok={ok}" + (f" message={detail}" if detail else ""))
    except Exception as exc:  # noqa: BLE001 - always return JSON to the GUI
        result = {"ok": False, "message": f"{exc.__class__.__name__}: {exc}"}
        log_line(f"api action={action} EXCEPTION {exc.__class__.__name__}: {exc}")
    print(json.dumps(result, ensure_ascii=False))
    return 0
