"""Command line interface for TabBridge."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import __version__
from . import evdev
from .adb import (
    ScrcpyControl,
    adb_connect,
    ensure_fast_adb_server,
    prefer_libusb_backend,
    adb_pair,
    adb_try_connect,
    enable_wireless_from_usb,
    find_adb,
    get_usb_wlan_ip,
    is_wireless_serial,
    list_adb_devices,
    mdns_services,
    pick_serial,
)
from .audio import AudioForwarder, AudioSink
from .clipboard import ClipboardSync, detect_backend
from .cursor import X11Cursor, list_monitors
from .daemon import TabBridge
from .inputs import auto_device_lists, select_input_devices
from .keymap import KEY_NAME_TO_CODE
from .state import load_state, save_state
from .profile import (
    EDGE_SIDE_LABELS,
    _DEFAULT_PROFILE,
    _MOUSE_BUTTON_LABELS,
    _PROFILE_PRESETS,
    normalize_profile as _normalize_profile,
    profile_summary as _profile_summary,
)
from .protocol import (
    KEYBOARD_REPORT_DESC,
    MOUSE_REPORT_DESC,
    HID_ID_KEYBOARD,
    HID_ID_MOUSE,
    UhidKeyboard,
    UhidMouse,
    uhid_create,
    uhid_input,
)


def _print_devices() -> int:
    print("输入设备（evdev）：")
    print(f"  {'路径':22s} {'类型':10s} 名称")
    infos = evdev.list_devices()
    if not infos:
        print("  （未找到任何输入设备；请确认当前用户在 input 组：id -nG）")
    for d in infos:
        kinds = []
        if d.is_mouse:
            kinds.append("鼠标")
        if d.is_keyboard:
            kinds.append("键盘")
        if not kinds:
            if d.has_rel:
                kinds.append("相对")
            elif d.has_abs:
                kinds.append("绝对")
            else:
                kinds.append("-")
        print(f"  {d.path:22s} {','.join(kinds):10s} {d.name}")

    auto_mouse_infos, auto_key_infos = auto_device_lists(infos)
    print("\n自动纳管（全部物理键鼠 + RustDesk 远程虚拟键鼠，运行中每 2 秒刷新）：")
    print("  鼠标：", ", ".join(f"{d.path}({d.name})" for d in auto_mouse_infos) or "（无）")
    print("  键盘：", ", ".join(f"{d.path}({d.name})" for d in auto_key_infos) or "（无）")

    monitors = list_monitors()
    st = load_state()
    if st:
        print("\n记住的状态：")
        if st.get("serial"):
            print("  ADB 设备：", st["serial"])
        if st.get("mouse_names"):
            print("  鼠标    ：", ", ".join(st["mouse_names"]))
        if st.get("keyboard_names"):
            print("  键盘    ：", ", ".join(st["keyboard_names"]))

    print("\nXWayland 显示器（用于 --edge-monitor）：")
    if monitors:
        for m in monitors:
            print(f"  {m}")
    else:
        print("  （xrandr 不可用，或没有 X11 DISPLAY）")
    return 0


def _selftest() -> int:
    """Verify protocol serialization against scrcpy-derived expectations."""
    assert MOUSE_REPORT_DESC == bytes.fromhex(
        "05010902a1010901a1000509190129051500250195057501810295017503810105"
        "010930093109381581257f750895038106050c0a38021581257f750895018106c0c0"
    )
    assert KEYBOARD_REPORT_DESC == bytes.fromhex(
        "05010906a101050719e029e7150025017501950881027508950181010508190129"
        "0575019505910275039501910105071900296515002565750895068100c0"
    )
    assert len(MOUSE_REPORT_DESC) == 67
    assert len(KEYBOARD_REPORT_DESC) == 63

    # UHID_CREATE layout
    msg = uhid_create(HID_ID_KEYBOARD, b"\x05\x01", "K")
    assert msg == bytes([12, 0, 1, 0, 0, 0, 0, 1, ord("K"), 0, 2, 0x05, 0x01]), msg.hex()
    # UHID_INPUT layout
    msg = uhid_input(HID_ID_MOUSE, bytes([1, 2, 3, 4, 5]))
    assert msg == bytes([13, 0, 2, 0, 5, 1, 2, 3, 4, 5]), msg.hex()

    # Mouse motion splitting + button bits + scroll residuals
    sent: list[bytes] = []
    mouse = UhidMouse(sent.append)
    mouse.update(buttons=1, dx=300, dy=-200)
    assert len(sent) >= 3
    assert sent[0][0] == 13 and sent[0][1:3] == b"\x00\x02"
    # decode reports
    reports = [m[5:] for m in sent]
    total_x = sum(r[1] - 256 if r[1] > 127 else r[1] for r in reports)
    total_y = sum(r[2] - 256 if r[2] > 127 else r[2] for r in reports)
    assert total_x == 300 and total_y == -200, (total_x, total_y)
    assert all(r[0] & 1 for r in reports)

    sent.clear()
    mouse = UhidMouse(sent.append)
    mouse.update(buttons=0, vscroll=0.5)
    assert not sent, "0.5 wheel must be accumulated, not sent"
    mouse.update(buttons=0, vscroll=0.5)
    assert len(sent) == 1 and sent[0][5:][3] == 1, sent

    # Keyboard: A press/release and Shift modifier
    sent.clear()
    kb = UhidKeyboard(sent.append)
    kb.key_event(30, True)   # KEY_A -> usage 0x04
    kb.key_event(42, True)   # KEY_LEFTSHIFT -> mod bit 1 << 1
    assert sent[0][5:] == bytes([0, 0, 4, 0, 0, 0, 0, 0]), sent[0].hex()
    assert sent[1][5:] == bytes([2, 0, 4, 0, 0, 0, 0, 0]), sent[1].hex()
    kb.release_all()
    assert sent[-1][5:] == bytes(8), sent[-1].hex()

    print("自检通过：协议编码 + HID 报告正常")
    return 0


def _prompt(label: str, default: str = "") -> str:
    try:
        answer = input(label).strip()
    except EOFError:
        return default
    return answer or default


def _resolve_serial(adb: str, state: dict, requested: str | None,
                    connect: str | None) -> str:
    if connect:
        print(adb_connect(adb, connect))
        if not requested or requested == "auto":
            requested = connect
    auto_requested = not requested or requested == "auto"

    if requested and not auto_requested and is_wireless_serial(requested):
        if requested not in list_adb_devices(adb):
            print(f"正在连接无线设备 {requested} …")
            ok, out = adb_try_connect(adb, requested)
            if not ok:
                # Wireless debugging picks a new port every time it is toggled
                # or after reconnects. Look for the tablet's current
                # `_adb-tls-connect._tcp` service with the same IP and connect
                # to the new port automatically.
                host = requested.rsplit(":", 1)[0]
                _pairing, connecting = mdns_services(adb)
                for cand in connecting:
                    if cand.rsplit(":", 1)[0] == host:
                        print(f"端口已变化，尝试连接新地址 {cand} …")
                        ok2, out2 = adb_try_connect(adb, cand)
                        if ok2:
                            requested = cand
                            state["serial"] = cand
                            state["wireless_serial"] = cand
                            save_state(state)
                            print(f"已自动使用新端口连接：{cand}")
                            ok = True
                            break
                        out = out2 or out
            if not ok:
                raise RuntimeError(
                    f"无法连接 {requested}：{out or '未知错误'}。"
                    "请确认平板与电脑在同一局域网，且平板的“无线调试”已开启；"
                    "也可以到托盘“连接”页重新发现或配对"
                )

    if requested and not auto_requested and is_wireless_serial(requested):
        if state.get("wireless_serial") != requested:
            state["wireless_serial"] = requested
            save_state(state)

    # Auto mode prefers a USB-attached device when available: USB ADB is far
    # more stable than wireless (no Wi-Fi latency spikes).  The remembered
    # wireless address is kept in state["wireless_serial"] for fallback when
    # the USB cable is unplugged.
    prefer_usb = bool(state.get("prefer_usb", True))
    if auto_requested and prefer_usb:
        try:
            serials = list_adb_devices(adb)
        except RuntimeError:
            serials = []
        usb = [s for s in serials if not is_wireless_serial(s)]
        if usb:
            serial = usb[0]
            prev = state.get("serial")
            if prev and prev != serial:
                if is_wireless_serial(prev):
                    print(f"检测到 USB 有线连接，自动优先使用 USB：{serial}"
                          f"（已记住无线地址 {prev}，拔线后可自动回退）")
                else:
                    print(f"自动优先使用 USB 有线设备：{serial}")
            if prev != serial:
                state["serial"] = serial
                save_state(state)
            return serial

    preferred = state.get("serial")
    if not (preferred and is_wireless_serial(preferred)):
        remembered_wireless = state.get("wireless_serial")
        if not (remembered_wireless and is_wireless_serial(remembered_wireless)):
            from .state import recover_wireless_serial_from_log
            remembered_wireless = recover_wireless_serial_from_log() or ""
            if remembered_wireless:
                state["wireless_serial"] = remembered_wireless
                save_state(state)
                print(f"从历史日志恢复记住的无线地址：{remembered_wireless}")
        preferred = remembered_wireless if remembered_wireless and is_wireless_serial(
            remembered_wireless) else None
    if auto_requested and preferred and is_wireless_serial(preferred):
        serials = list_adb_devices(adb)
        if preferred not in serials:
            print(f"正在重连上次的无线设备 {preferred} …")
            ok, _out = adb_try_connect(adb, preferred, timeout=6.0)
            if not ok:
                host = preferred.rsplit(":", 1)[0]
                _pairing, connecting = mdns_services(adb)
                for cand in connecting:
                    if cand.rsplit(":", 1)[0] == host:
                        ok, _out = adb_try_connect(adb, cand, timeout=6.0)
                        if ok:
                            preferred = cand
                            break
            if ok:
                state["serial"] = preferred
                state["wireless_serial"] = preferred
                save_state(state)
                print(f"已重连无线设备：{preferred}")
            else:
                print("上次的无线设备暂时连不上，尝试使用当前已连接的其他设备…")
                preferred = None

    serial = pick_serial(adb, requested, preferred=preferred)
    changed = state.get("serial") != serial
    if is_wireless_serial(serial) and state.get("wireless_serial") != serial:
        state["wireless_serial"] = serial
        changed = True
    if changed:
        state["serial"] = serial
        save_state(state)
    return serial


def _cmd_pair(args: argparse.Namespace) -> int:
    adb = args.adb or find_adb()
    state = load_state()
    print("无线调试配对（Android 11 及以上）")
    print("请先在平板：设置 → 开发者选项 → 无线调试 中打开开关。")

    pairing, connecting = mdns_services(adb)
    if pairing:
        print("mDNS 发现配对服务：" + ", ".join(pairing))
    if connecting:
        print("mDNS 发现已配对连接服务：" + ", ".join(connecting))

    ip = args.ip
    pair_port = args.pair_port
    code = args.code
    connect_port = args.connect_port

    if not ip:
        if pairing:
            ip = pairing[0].rsplit(":", 1)[0]
            print(f"自动使用平板 IP：{ip}")
        else:
            default_ip = ""
            usb = [s for s in list_adb_devices(adb) if not is_wireless_serial(s)]
            if len(usb) == 1:
                default_ip = get_usb_wlan_ip(adb, usb[0]) or ""
            hint = f"（默认 {default_ip}，回车使用）" if default_ip else ""
            ip = _prompt(f"平板 IP 地址{hint}：", default_ip)
    if not ip:
        raise RuntimeError("需要平板 IP 地址（在平板“无线调试”页面可查看）")

    if not pair_port:
        found = [a for a in pairing if a.rsplit(":", 1)[0] == ip]
        if found:
            pair_port = found[0].rsplit(":", 1)[1]
            print(f"自动发现配对端口：{pair_port}")
        else:
            pair_port = _prompt("配对端口（平板“使用配对码配对设备”弹窗里的端口）：")
    if not pair_port:
        raise RuntimeError("需要配对端口")

    if not code:
        code = _prompt("配对码（平板弹窗里的 6 位数字）：")
    if not code:
        raise RuntimeError("需要配对码")

    pair_addr = f"{ip}:{pair_port}"
    print(f"正在配对 {pair_addr} …")
    ok, out = adb_pair(adb, pair_addr, code)
    if out:
        print(out)
    if not ok:
        raise RuntimeError("配对失败：请确认 IP、配对端口和配对码正确，且平板弹窗还没关闭")
    print("配对成功，正在连接…")

    _pairing, connecting = mdns_services(adb)
    connect_addr: str | None = None
    if connect_port:
        cp = str(connect_port)
        connect_addr = cp if ":" in cp else f"{ip}:{cp}"
    else:
        found = [a for a in connecting if a.rsplit(":", 1)[0] == ip]
        if found:
            connect_addr = found[0]
            print(f"自动发现连接端口：{connect_addr.rsplit(':', 1)[1]}")
        elif len(connecting) == 1:
            connect_addr = connecting[0]
            print(f"自动发现连接服务：{connect_addr}")
        else:
            cp = _prompt("连接端口（平板“无线调试”主页面的端口，不是配对端口）：")
            if cp:
                connect_addr = cp if ":" in cp else f"{ip}:{cp}"
    if not connect_addr:
        raise RuntimeError(
            f"已配对，但需要连接端口：请运行 tabbridge connect {ip}:连接端口"
        )

    ok, out = adb_try_connect(adb, connect_addr, timeout=8.0)
    if not ok:
        raise RuntimeError(
            f"已配对，但连接 {connect_addr} 失败：{out or '未知错误'}。"
            "请确认填的是无线调试主页面上的连接端口（不是配对端口）"
        )
    state["serial"] = connect_addr
    state["wireless_serial"] = connect_addr
    save_state(state)
    print(f"已连接并保存默认无线设备：{connect_addr}")
    print("以后直接运行 tabbridge 会自动重连它。")
    return 0


def _cmd_connect(args: argparse.Namespace) -> int:
    adb = args.adb or find_adb()
    state = load_state()
    address = args.address
    if not address:
        _pairing, connecting = mdns_services(adb)
        if connecting:
            print("mDNS 发现连接服务：" + ", ".join(connecting))
        if len(connecting) == 1:
            address = connecting[0]
            print(f"自动选择：{address}")
        else:
            default = state.get("serial") or ""
            if not is_wireless_serial(default):
                default = ""
            hint = f"（默认 {default}，回车使用）" if default else ""
            address = _prompt(f"无线调试地址 IP:端口{hint}：", default)
    if not address:
        raise RuntimeError("需要无线调试地址，例如 192.168.1.20:37001（无线调试主页面显示）")
    print(f"正在连接 {address} …")
    ok, out = adb_try_connect(adb, address, timeout=8.0)
    if not ok:
        raise RuntimeError(
            f"连接 {address} 失败：{out or '未知错误'}。"
            "请确认平板与电脑在同一局域网，无线调试已开启，并填写主页面上的连接端口"
        )
    state["serial"] = address
    state["wireless_serial"] = address
    save_state(state)
    print(f"已连接并保存默认无线设备：{address}")
    return 0


def _cmd_wifi(args: argparse.Namespace) -> int:
    adb = args.adb or find_adb()
    state = load_state()
    serials = list_adb_devices(adb)
    usb = [s for s in serials if not is_wireless_serial(s)]
    if args.serial:
        serial = args.serial
        if serial not in usb:
            raise RuntimeError(f"{serial} 不是当前已连接的 USB 设备（当前：{', '.join(serials) or '无'}）")
    elif len(usb) == 1:
        serial = usb[0]
    elif not usb:
        raise RuntimeError(
            "需要先用 USB 线连接平板并授权 USB 调试；"
            "只有无线时请用 tabbridge pair 配对"
        )
    else:
        raise RuntimeError("连接了多个 USB 设备，请用 --serial 指定：" + ", ".join(usb))

    address = enable_wireless_from_usb(adb, serial, port=args.port, log=print)
    state["serial"] = address
    state["wireless_serial"] = address
    save_state(state)
    print(f"已切换到无线连接并保存：{address}")
    print("现在可以拔掉 USB 线；以后直接运行 tabbridge 会自动重连它。")
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    print("TabBridge 环境检查")
    print("=" * 42)
    state = load_state()

    adb: str | None = None
    try:
        adb = args.adb or find_adb()
        ver = subprocess.run([adb, "version"], capture_output=True, text=True, timeout=5)
        first = (ver.stdout or ver.stderr).splitlines()[0] if (ver.stdout or ver.stderr) else "adb"
        print(f"[√] adb：{adb}  ({first})")
    except Exception as exc:
        print(f"[×] adb 不可用：{exc}")
        print("    解决：sudo apt install adb")

    if adb:
        try:
            r = subprocess.run([adb, "devices", "-l"], capture_output=True, text=True, timeout=8)
            lines = [ln for ln in r.stdout.splitlines()[1:] if ln.strip()]
            if not lines:
                print("[!] 当前没有 ADB 设备：USB 插线并授权，或运行 tabbridge pair 配无线调试")
            else:
                print("[√] ADB 设备：")
                for line in lines:
                    parts = line.split()
                    serial = parts[0]
                    status = parts[1] if len(parts) > 1 else "?"
                    kind = "无线" if is_wireless_serial(serial) else "USB"
                    print(f"    {serial}  [{status}]  {kind}")
                    if status == "unauthorized":
                        print("    解决：解锁平板，在“允许 USB 调试吗？”弹窗中允许")
                    elif status == "offline":
                        print("    解决：重新插拔 USB，或重新运行 tabbridge pair/connect")
            pairing, connecting = mdns_services(adb)
            if pairing:
                print("    mDNS 配对服务：" + ", ".join(pairing))
            if connecting:
                print("    mDNS 连接服务：" + ", ".join(connecting))
        except Exception as exc:
            print(f"[!] 无法枚举 ADB 设备：{exc}")

    saved = state.get("serial")
    if saved:
        kind = "无线" if is_wireless_serial(saved) else "USB"
        print(f"[i] 记住的默认设备（{kind}）：{saved}")

    infos = evdev.list_devices()
    mice = [d for d in evdev.real_candidates(infos, "mouse")]
    kbs = [d for d in evdev.real_candidates(infos, "keyboard")]
    print(f"[√] 输入设备：{len(mice)} 个鼠标候选，{len(kbs)} 个键盘候选")
    remote_mice = evdev.remote_input_candidates(infos, "mouse")
    remote_kbs = evdev.remote_input_candidates(infos, "keyboard")
    if remote_mice or remote_kbs:
        labels = [d.name for d in remote_mice + remote_kbs]
        print("[√] 检测到远程控制虚拟输入（会一并接管）：" + ", ".join(labels))
    if state.get("mouse_names"):
        print("    上次记录的鼠标（仅诊断）：" + ", ".join(state["mouse_names"]))
    if state.get("keyboard_names"):
        print("    上次记录的键盘（仅诊断）：" + ", ".join(state["keyboard_names"]))
    if not mice or not kbs:
        print("    [!] 缺少鼠标或键盘候选：确认用户在 input 组（id -nG）")

    try:
        backend = detect_backend()
        print(f"[√] 剪贴板后端：{backend.name}")
    except Exception as exc:
        print(f"[!] 剪贴板后端不可用：{exc}（可安装 wl-clipboard 或 xclip）")

    audio_cmds = [c for c in ("pw-play", "pacat", "paplay", "aplay", "ffplay") if shutil.which(c)]
    if audio_cmds:
        print("[√] 音频输出候选：" + ", ".join(audio_cmds))
    else:
        print("[!] 找不到音频输出命令（安装 pipewire-bin 或 pulseaudio-utils）")

    try:
        r = subprocess.run(["pactl", "get-default-sink"], capture_output=True,
                           text=True, timeout=3)
        sink = (r.stdout or "").strip()
        if sink:
            print(f"[i] 当前默认音频输出：{sink}")
            rv = subprocess.run(["pactl", "get-sink-volume", "@DEFAULT_SINK@"],
                                capture_output=True, text=True, timeout=3)
            m = re.search(r"(\d+)%", rv.stdout or "")
            vol = int(m.group(1)) if m else None
            if vol is not None:
                print(f"    系统输出音量：{vol}%")
                if vol < 60:
                    print("    [!] 音量偏低：可用 wpctl set-volume @DEFAULT_AUDIO_SINK@ 0.8 提高，"
                          "或在 TabBridge 加 --audio-volume 1.5/2.0")
            if "bluez" in sink or "bluez" in (r.stderr or ""):
                print("    [!] 默认输出是蓝牙设备：蓝牙本身会增加约 100~300ms 延迟；"
                      "想低延迟请用有线/模拟扬声器（--audio-target 或 pactl set-default-sink）")
        rs = subprocess.run(["pactl", "list", "short", "sinks"], capture_output=True,
                            text=True, timeout=3)
        sinks = []
        for line in (rs.stdout or "").splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                sinks.append(parts[1])
        if sinks:
            print("[i] 可选音频输出（--audio-target）：" + ", ".join(sinks[:6]))
    except Exception:
        pass

    try:
        import tabbridge.adbstorage as storage
        if storage.fuse is None:
            print("[!] FUSE Python 模块缺失：sudo apt install python3-fuse fuse3")
        elif not os.path.exists("/dev/fuse"):
            print("[!] /dev/fuse 不存在：需要内核 FUSE 支持")
        else:
            mp = os.path.expanduser("~/tablet")
            mounted = storage.is_mounted(mp)
            print(f"[√] FUSE 可用（python3-fuse、/dev/fuse）；{mp}：{'已挂载' if mounted else '未挂载'}")
    except Exception as exc:
        print(f"[!] FUSE 检查失败：{exc}")

    monitors = list_monitors()
    if monitors:
        print("[√] XWayland 显示器（边缘穿越用）：" + ", ".join(str(m) for m in monitors))
    else:
        print("[i] 未发现 XWayland 显示器；快捷键和鼠标侧键仍可用，边缘穿越不可用")
    return 0


# --------------------------------------------------------------------------- #
# 交互式启动向导
# --------------------------------------------------------------------------- #

def _choose(title: str, options: list[str], default: int = 1) -> int:
    print(title)
    for i, opt in enumerate(options, 1):
        print(f"  [{i}] {opt}")
    while True:
        raw = _prompt(f"请选择 1-{len(options)}（直接回车 = {default}）：", str(default))
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return int(raw)
        print("输入无效，请重新输入。")


def _yesno(label: str, default: bool = True) -> bool:
    hint = "[Y/n]" if default else "[y/N]"
    while True:
        ans = _prompt(f"{label} {hint}：", "").strip().lower()
        if not ans:
            return default
        if ans in ("y", "yes", "是", "1"):
            return True
        if ans in ("n", "no", "否", "0"):
            return False
        print("请输入 y 或 n。")


def _wizard_connection(adb: str, state: dict, adb_override: str | None) -> str:
    print("\n===== 第 1 步：选择连接方式 =====")
    try:
        serials = list_adb_devices(adb)
    except Exception:
        serials = []
    if serials:
        for s in serials:
            kind = "无线" if is_wireless_serial(s) else "USB"
            print(f"  当前已连接：{s}（{kind}）")
    else:
        print("  当前没有已连接的 ADB 设备")
    saved = state.get("serial")
    if saved:
        kind = "无线" if is_wireless_serial(saved) else "USB"
        print(f"  上次使用：{saved}（{kind}）")

    options = [
        "自动（当前设备 / 自动重连上次的无线设备）",
        "无线调试配对（Android 11+，平板显示配对码）",
        "连接已配对的无线设备（mDNS 自动发现 / 手动地址）",
        "从 USB 切换到无线（adb tcpip 5555，可拔掉 USB）",
    ]
    while True:
        choice = _choose("连接方式：", options, default=1)
        try:
            if choice == 1:
                serial = _resolve_serial(adb, state, None, None)
                state["serial"] = serial
                save_state(state)
                print(f"已选择设备：{serial}")
                return serial
            if choice == 2:
                _cmd_pair(argparse.Namespace(ip=None, pair_port=None,
                                             connect_port=None, code=None, adb=adb_override))
            elif choice == 3:
                _cmd_connect(argparse.Namespace(address="", adb=adb_override))
            else:
                _cmd_wifi(argparse.Namespace(serial=None, port=5555, adb=adb_override))
            new_state = load_state()
            serial = new_state.get("serial")
            if not serial:
                raise RuntimeError("连接后没有保存到设备地址")
            state.clear()
            state.update(new_state)
            print(f"已选择设备：{serial}")
            return serial
        except RuntimeError as exc:
            print(f"\n错误：{exc}")
            if not _yesno("重新选择连接方式？", True):
                raise


def _wizard_custom(state: dict, base: dict) -> dict:
    print("\n--- 自定义配置（直接回车使用默认值）---")
    p = dict(base)
    p["clipboard"] = _yesno("启用纯文本剪贴板双向同步？", bool(base["clipboard"]))
    p["audio"] = _yesno("把平板声音转发到电脑扬声器？", bool(base["audio"]))
    if p["audio"]:
        raw = _prompt(f"音频延迟毫秒数（默认 {base['audio_latency_ms']}）：",
                      str(base["audio_latency_ms"]))
        try:
            p["audio_latency_ms"] = max(20, int(raw))
        except ValueError:
            print("输入无效，使用默认值。")
        raw = _prompt(f"音频音量倍率（1.0 原始，2.0 放大；默认 {base['audio_volume']}）：",
                      str(base["audio_volume"]))
        try:
            p["audio_volume"] = min(4.0, max(0.1, float(raw)))
        except ValueError:
            print("输入无效，使用默认值。")
        target = _prompt(
            "音频输出设备（留空=系统默认；可先用 pactl list short sinks 查看）：",
            base.get("audio_target") or "",
        )
        p["audio_target"] = target.strip() or None
    p["mount"] = _yesno("挂载平板 /sdcard 到电脑目录？", bool(base["mount"]))
    if p["mount"]:
        p["mountpoint"] = _prompt(f"挂载目录（默认 {base['mountpoint']}）：",
                                   base["mountpoint"])
        p["mountpoint"] = os.path.expanduser(p["mountpoint"])
    mouse_values = ["forward", "back", "both", "none"]
    mouse_labels = [_MOUSE_BUTTON_LABELS[v] for v in mouse_values]
    default_mouse = mouse_values.index(base["toggle_mouse_button"]) + 1
    midx = _choose("鼠标侧键切换模式：", mouse_labels, default=default_mouse)
    p["toggle_mouse_button"] = mouse_values[midx - 1]
    key = _prompt(f"键盘切换键（Linux 按键名，默认 {base['toggle_key']}）：",
                  base["toggle_key"])
    if key not in KEY_NAME_TO_CODE:
        print(f"未知按键名 {key}，改为 KEY_INSERT")
        key = "KEY_INSERT"
    p["toggle_key"] = key
    p["edge_monitor"] = None
    if _yesno("启用鼠标到达显示器边缘自动切换？", bool(base.get("edge_monitor"))):
        monitors = list_monitors()
        if monitors:
            mi = _choose("选择用于边缘穿越的显示器：",
                         [str(m) for m in monitors], default=1)
            p["edge_monitor"] = monitors[mi - 1].name
            sides = ["right", "left", "top", "bottom"]
            si = _choose("从哪条边穿到平板：",
                         ["右边", "左边", "上边", "下边"],
                         default=sides.index(base.get("edge_side", "right")) + 1)
            p["edge_side"] = sides[si - 1]
        else:
            print("未发现 XWayland 显示器，已禁用边缘穿越。")
    raw = _prompt(f"鼠标速度倍率（默认 {base['mouse_scale']}）：",
                  str(base["mouse_scale"]))
    try:
        p["mouse_scale"] = float(raw)
    except ValueError:
        print("输入无效，使用默认值。")
    return _normalize_profile(p)


def _wizard_profile(state: dict) -> dict:
    print("\n===== 第 2 步：选择使用场景 =====")
    last = state.get("wizard_profile")
    entries: list[tuple[str, dict | None]] = []
    labels: list[str] = []
    for key, label, overrides in _PROFILE_PRESETS:
        base = dict(_DEFAULT_PROFILE)
        base.update(overrides)
        entries.append((key, _normalize_profile(base)))
        labels.append(label)
    default_index = 1
    if isinstance(last, dict):
        entries.append(("last", _normalize_profile(last)))
        labels.append("上次使用的配置（沿用上次场景和切换方式）")
        default_index = len(labels)
    entries.append(("custom", None))
    labels.append("自定义配置（逐项选择）")

    idx = _choose("请选择场景（直接回车使用默认）：", labels, default=default_index)
    key, profile = entries[idx - 1]
    if key == "custom":
        profile = _wizard_custom(state, _normalize_profile(last))
    elif profile is None:
        profile = _normalize_profile(last)
    profile = _normalize_profile(profile)
    state["wizard_profile"] = profile
    save_state(state)
    return profile


def _cmd_wizard(args: argparse.Namespace) -> int:
    adb = args.adb or find_adb()
    state = load_state()
    print("=" * 52)
    print("  TabBridge 交互式启动向导")
    print("=" * 52)
    serial = _wizard_connection(adb, state, args.adb)
    profile = _wizard_profile(state)
    print("\n===== 第 3 步：确认并启动 =====")
    print(f"  设备：{serial}")
    print(f"  配置：{_profile_summary(profile)}")
    if not _yesno("确认启动？", True):
        print("已取消。")
        return 0
    ns = argparse.Namespace(
        adb=args.adb,
        serial=serial,
        connect=None,
        server=None,
        mouse=None,
        keyboard_kind=None,
        toggle_key=profile["toggle_key"],
        toggle_mouse_button=profile["toggle_mouse_button"],
        mouse_scale=profile["mouse_scale"],
        mouse_hz=profile.get("mouse_hz", 125.0),
        edge_monitor=profile["edge_monitor"],
        edge_side=profile["edge_side"],
        display=None,
        no_clipboard=not profile["clipboard"],
        clipboard_backend="auto",
        clipboard_interval=0.4,
        audio=profile["audio"],
        audio_latency_ms=profile["audio_latency_ms"],
        audio_volume=profile["audio_volume"],
        audio_target=profile.get("audio_target"),
        rediscover_inputs=False,
        probe_seconds=profile["probe_seconds"],
        mount=profile["mount"],
        tether=profile.get("tether", False),
        mountpoint=profile["mountpoint"],
        android_path="/sdcard",
        verbose=False,
    )
    return _run_bridge(ns)


def _run_bridge(args: argparse.Namespace) -> int:
    adb = args.adb or find_adb()
    ensure_fast_adb_server(adb, lambda line: print(line))
    state = load_state()
    serial = _resolve_serial(adb, state, args.serial, args.connect)
    print(f"ADB 设备：{serial}" + ("（自动）" if not args.serial else ""))
    if is_wireless_serial(serial):
        print(f"连接方式：无线 ADB（{serial}）")
    else:
        print(f"连接方式：USB 有线（{serial}）")
    linkmon = None
    if is_wireless_serial(serial):
        try:
            from .linkmon import WirelessLinkMonitor
            linkmon = WirelessLinkMonitor(serial.rsplit(":", 1)[0], log=print)
            linkmon.start()
        except Exception as exc:
            print(f"提示：无线链路监测未启动（{exc}）")

    infos = evdev.list_devices()
    try:
        mouse_infos, keyboard_infos = select_input_devices(
            infos,
            state,
            mouse_args=args.mouse,
            keyboard_args=args.keyboard_kind,
            probe_seconds=args.probe_seconds,
            rediscover=args.rediscover_inputs,
        )
    except ValueError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        print("运行 tabbridge devices 可列出输入设备。", file=sys.stderr)
        return 2
    # Record the currently present physical device names for diagnostics.
    # Auto mode always opens all physical candidates (and hotplug rescans), so
    # these names no longer restrict which device may type/click.
    phys_mice = [d.name for d in mouse_infos if not evdev.is_remote_input_device(d)]
    phys_keys = [d.name for d in keyboard_infos if not evdev.is_remote_input_device(d)]
    if phys_mice:
        state["mouse_names"] = phys_mice
    if phys_keys:
        state["keyboard_names"] = phys_keys
    save_state(state)

    edge = None
    if args.edge_monitor:
        try:
            edge = X11Cursor(args.edge_monitor, args.edge_side, args.display)
            print(f"边缘穿越：{edge.monitor} 的 {edge.side} 边缘")
        except Exception as exc:
            print(f"警告：边缘穿越已关闭（{exc}）", file=sys.stderr)

    control = ScrcpyControl(
        serial=serial,
        adb=adb,
        server_path=args.server,
        log=(lambda line: print(line)) if args.verbose else (lambda line: None),
        log_level="debug" if args.verbose else "warn",
        audio=args.audio,
    )

    clipboard_sync = None
    if not args.no_clipboard:
        try:
            backend = detect_backend(args.clipboard_backend)
            clipboard_sync = ClipboardSync(
                control,
                backend,
                log=print,
                interval=args.clipboard_interval,
            )
            control.on_clipboard = clipboard_sync.on_device_clipboard
            print(f"剪贴板同步：已开启（{backend.name}，电脑 ⇄ 平板 纯文本）")
        except Exception as exc:
            print(f"警告：剪贴板同步已关闭（{exc}）", file=sys.stderr)
    else:
        print("剪贴板同步：关闭")

    print("正在启动 scrcpy-server（不传输画面）…")
    control.start()
    if clipboard_sync is not None:
        try:
            clipboard_sync.start()
        except Exception as exc:
            print(f"警告：无法启动剪贴板同步（{exc}）", file=sys.stderr)
            clipboard_sync = None
    print("已连接，正在创建虚拟键鼠（UHID）…")

    toggle_mouse_map = {
        "back": (evdev.BTN_SIDE,),
        "forward": (evdev.BTN_EXTRA,),
        "both": (evdev.BTN_SIDE, evdev.BTN_EXTRA),
        "none": (),
    }
    tether = None
    if getattr(args, "tether", False):
        try:
            from .tether import GnirehtetTether
            tether = GnirehtetTether(adb, serial, log=print)
            tether.start()
        except Exception as exc:
            print(f"警告：USB 网络共享已关闭（{exc}）", file=sys.stderr)
            tether = None

    bridge = TabBridge(
        control=control,
        mouse_infos=mouse_infos,
        keyboard_infos=keyboard_infos,
        toggle_key_name=args.toggle_key,
        edge=edge,
        mouse_scale=args.mouse_scale,
        toggle_mouse_buttons=toggle_mouse_map[args.toggle_mouse_button],
        auto_discover=not (args.mouse or args.keyboard_kind),
        mouse_hz=getattr(args, "mouse_hz", 125.0),
    )

    audio_forwarder = None
    if args.audio:
        try:
            if control.audio_socket is None:
                raise RuntimeError("scrcpy-server 没有提供音频 socket")
            sink = AudioSink(args.audio_latency_ms, log=print, target=args.audio_target)
            audio_forwarder = AudioForwarder(
                control.audio_socket, sink, log=print, gain=args.audio_volume
            )
            audio_forwarder.start()
        except Exception as exc:
            print(f"警告：音频转发已关闭（{exc}）", file=sys.stderr)
            audio_forwarder = None
            if control.audio_socket is not None:
                try:
                    control.audio_socket.close()
                except OSError:
                    pass
                control.audio_socket = None

    # Optional ADB-backed FUSE storage, in a child process so it stays
    # isolated from signal handling and can be unmounted on exit.
    mount_proc = None
    mount_mp = None
    if args.mount:
        from .adbstorage import is_mounted, unmount
        mount_mp = os.path.abspath(os.path.expanduser(args.mountpoint))
        mounted_ok = False
        if is_mounted(mount_mp):
            try:
                os.listdir(mount_mp)
                mounted_ok = True
            except OSError:
                print(f"检测到 {mount_mp} 是失效的旧挂载，正在卸载后重新挂载…")
                unmount(mount_mp)
        if mounted_ok:
            print(f"Android 存储已经挂载在 {mount_mp}")
        else:
            env = os.environ.copy()
            project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            env["PYTHONPATH"] = project_root + (
                os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
            )
            cmd = [
                sys.executable, "-m", "tabbridge", "mount",
                "--serial", serial,
                "--mountpoint", mount_mp,
                "--android-path", args.android_path,
                "--adb", adb,
            ]
            mount_proc = subprocess.Popen(cmd, env=env)
            time.sleep(0.8)
            if mount_proc.poll() is not None:
                print(f"警告：存储挂载失败（退出码 {mount_proc.returncode}），"
                      "继续运行但不挂载", file=sys.stderr)
                mount_proc = None
            else:
                print(f"Android 存储已挂载到 {mount_mp}")

    mouse_hint = "" if args.toggle_mouse_button == "none" else " 或 点击鼠标侧键"
    edge_hint = (f"，或把鼠标移到 {args.edge_monitor} 的 {args.edge_side} 边缘继续推"
                 if edge else "")
    print(f"电脑模式：按 {args.toggle_key}{mouse_hint}{edge_hint} 即可控制平板")

    def _stop(_signum, _frame):
        raise KeyboardInterrupt

    old_int = signal.signal(signal.SIGINT, _stop)
    old_term = signal.signal(signal.SIGTERM, _stop)
    try:
        bridge.run()
    except KeyboardInterrupt:
        pass
    finally:
        signal.signal(signal.SIGINT, old_int)
        signal.signal(signal.SIGTERM, old_term)
        if mount_proc is not None:
            mount_proc.terminate()
            try:
                mount_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                mount_proc.kill()
                mount_proc.wait(timeout=2)
            if mount_mp:
                try:
                    from .adbstorage import is_mounted, unmount
                    if is_mounted(mount_mp):
                        unmount(mount_mp)
                except Exception:
                    pass
        if linkmon is not None:
            try:
                linkmon.stop()
                print(linkmon.summary())
            except Exception:
                pass
        if tether is not None:
            tether.stop()
        if audio_forwarder is not None:
            audio_forwarder.stop()
        if clipboard_sync is not None:
            clipboard_sync.stop()
        bridge.close()
        control.close()
        if edge is not None:
            edge.close()
    print("已停止。")
    if bridge.connection_lost is not None:
        print("连接已断开（无线调试端口可能变化）；请重新运行 tabbridge，"
              "会自动使用 state 中最新的无线端口。", file=sys.stderr)
        return 4
    return 0


def _mount_storage(args: argparse.Namespace) -> int:
    adb = args.adb or find_adb()
    state = load_state()
    serial = _resolve_serial(adb, state, args.serial, args.connect)
    print(f"ADB 设备：{serial}" + ("（自动）" if not args.serial else ""))
    from .adbstorage import run_mount
    run_mount(adb, serial, args.mountpoint, args.android_path)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="tabbridge",
        description="用 ADB 把 Android 平板/手机变成外接键鼠 + 剪贴板 + 音频 + 存储挂载"
                    "（不传输画面）。终端里直接运行 tabbridge 会进入交互式启动向导",
    )
    p.add_argument("--version", action="version", version=f"TabBridge {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("devices", help="列出输入设备和 XWayland 显示器")
    sub.add_parser("selftest", help="运行协议编码自检（无需平板）")

    mount = sub.add_parser("mount", help="用 FUSE 把平板 /sdcard 挂载到电脑目录")
    mount.add_argument("-s", "--serial", help="ADB 序列号或 IP:端口（默认自动）")
    mount.add_argument("--connect", metavar="IP:PORT", help="先执行 adb connect IP:端口")
    mount.add_argument("--adb", help="adb 可执行文件路径")
    mount.add_argument("--mountpoint", default=os.path.expanduser("~/tablet"),
                       help="电脑挂载目录（默认 ~/tablet）")
    mount.add_argument("--android-path", default="/sdcard",
                       help="要挂载的 Android 目录（默认 /sdcard）")
    mount.add_argument("-v", "--verbose", action="store_true")

    run = sub.add_parser("run", help="启动键鼠桥接")
    run.add_argument("-s", "--serial", help="ADB 序列号或 IP:端口（默认自动/记住的无线设备）")
    run.add_argument("--connect", metavar="IP:PORT", help="先执行 adb connect IP:端口")
    run.add_argument("--adb", help="adb 可执行文件路径")
    run.add_argument("--server", help="scrcpy-server 路径（默认用内置的）")
    run.add_argument("--mouse", action="append",
                     help="只接管指定鼠标 evdev 路径或名字（默认自动纳管全部候选）")
    run.add_argument("--keyboard", dest="keyboard_kind", action="append",
                     help="只接管指定键盘 evdev 路径或名字（默认自动纳管全部候选）")
    run.add_argument("--toggle-key", default="KEY_INSERT",
                     help="切换电脑/平板模式的键盘按键名（默认 KEY_INSERT）")
    run.add_argument("--toggle-mouse-button",
                     choices=["back", "forward", "both", "none"], default="forward",
                     help="也能切换模式的鼠标侧键（默认 forward / 前进侧键）")
    run.add_argument("--mouse-hz", type=float, default=125.0,
                     help="鼠标遥测上报频率（默认 125Hz；0=不合并，每次硬件事件立即发送）")
    run.add_argument("--mouse-scale", type=float, default=1.0,
                     help="鼠标相对位移倍率（默认 1.0）")
    run.add_argument("--edge-monitor", metavar="NAME",
                     help="用于边缘穿越的 XWayland 显示器名（如 HDMI-A-1）")
    run.add_argument("--edge-side", choices=["right", "left", "top", "bottom"],
                     default="right", help="从显示器哪条边穿到平板")
    run.add_argument("--display", help="查询鼠标位置的 X11 DISPLAY（默认 $DISPLAY）")
    run.add_argument("--no-clipboard", action="store_true",
                     help="关闭纯文本剪贴板双向同步")
    run.add_argument("--clipboard-backend", choices=["auto", "wl", "klipper", "xclip"],
                     default="auto", help="电脑剪贴板后端（默认 auto）")
    run.add_argument("--clipboard-interval", type=float, default=0.4,
                     help="电脑剪贴板轮询间隔秒数（默认 0.4）")
    run.add_argument("--audio", action="store_true",
                     help="把 Android 媒体播放声音转发到电脑扬声器（原始 PCM）")
    run.add_argument("--audio-latency-ms", type=int, default=50,
                     help="电脑音频缓冲/延迟毫秒数（默认 50，可试 30~40）")
    run.add_argument("--audio-volume", type=float, default=1.0,
                     help="音频软件音量倍率（1.0 原始，2.0 放大；默认 1.0）")
    run.add_argument("--audio-target", metavar="SINK",
                     help="指定音频输出设备（pw-play --target，如 alsa_output...；默认系统默认）")
    run.add_argument("--rediscover-inputs", action="store_true",
                     help="兼容旧参数（现在默认始终自动纳管全部键鼠并热插拔刷新）")
    run.add_argument("--probe-seconds", type=float, default=2.0,
                     help="兼容旧参数（默认不再等待活动探测）")
    run.add_argument("--tether", action="store_true",
                     help="USB 网络共享：让平板通过电脑网络上网（Gnirehtet + adb reverse）")
    run.add_argument("--mount", action="store_true",
                     help="运行时同时把 /sdcard 挂载到 --mountpoint")
    run.add_argument("--mountpoint", default=os.path.expanduser("~/tablet"),
                     help="挂载目录（默认 ~/tablet）")
    run.add_argument("--android-path", default="/sdcard",
                     help="要挂载的 Android 目录（默认 /sdcard）")
    run.add_argument("-v", "--verbose", action="store_true",
                     help="打印 scrcpy-server 日志行")

    pair = sub.add_parser("pair", help="无线调试配对并连接（Android 11+ 配对码）")
    pair.add_argument("--ip", help="平板 IP 地址（默认 mDNS 发现或提示输入）")
    pair.add_argument("--pair-port", help="配对端口（平板“使用配对码配对设备”弹窗）")
    pair.add_argument("--connect-port", help="连接端口（平板“无线调试”主页面的端口）")
    pair.add_argument("--code", help="配对码（平板弹窗里的 6 位数字）")
    pair.add_argument("--adb", help="adb 可执行文件路径")

    connect = sub.add_parser("connect", help="连接已经配对过的无线调试地址并保存")
    connect.add_argument("address", nargs="?", help="无线调试地址 IP:端口")
    connect.add_argument("--adb", help="adb 可执行文件路径")

    wifi = sub.add_parser("wifi", help="通过当前 USB 连接开启无线 TCP ADB（adb tcpip）")
    wifi.add_argument("-s", "--serial", help="USB 设备序列号（默认自动）")
    wifi.add_argument("--port", type=int, default=5555, help="无线 ADB 端口（默认 5555）")
    wifi.add_argument("--adb", help="adb 可执行文件路径")

    doctor = sub.add_parser("doctor", help="检查 ADB/输入/剪贴板/音频/FUSE 环境")
    doctor.add_argument("--adb", help="adb 可执行文件路径")

    wizard = sub.add_parser(
        "wizard", aliases=["start"],
        help="交互式启动向导：引导选择连接方式和场景（不带参数运行 tabbridge 即进入）",
    )
    wizard.add_argument("--adb", help="adb 可执行文件路径")

    tray = sub.add_parser(
        "tray", aliases=["gui"],
        help="系统托盘 + 设置界面（后台运行，无需终端保活）",
    )
    tray.add_argument("--adb", help="adb 可执行文件路径")
    tray.add_argument("--no-start", action="store_true",
                      help="只打开托盘/设置界面，不自动启动桥接")

    api = sub.add_parser("api", help=argparse.SUPPRESS)
    api.add_argument("action", help=argparse.SUPPRESS)

    logp = sub.add_parser("log", help="查看全局日志文件（托盘/桥接/API 所有日志）")
    logp.add_argument("-n", "--lines", type=int, default=50, help="显示最后 N 行（默认 50）")
    logp.add_argument("--path", action="store_true", help="只打印日志文件路径")
    return p


def _cmd_tray(args: argparse.Namespace) -> int:
    # 让托盘进程脱离终端会话：关掉终端窗口（SIGHUP）也不会退出。
    import signal as _signal
    try:
        os.setsid()
    except OSError:
        pass  # already a session/process-group leader
    try:
        _signal.signal(_signal.SIGHUP, _signal.SIG_IGN)
    except (AttributeError, OSError, ValueError):
        pass
    # 新版 Tauri 托盘程序优先（deb 安装为 /usr/bin/tabbridge-tray）。
    candidates = [
        os.environ.get("TABBRIDGE_TRAY_BIN"),
        shutil.which("tabbridge-tray"),
        str(Path(__file__).resolve().parent.parent
            / "desktop" / "src-tauri" / "target" / "release" / "tabbridge-tray"),
    ]
    for cand in candidates:
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            os.execv(cand, [cand, *(["--no-start"] if args.no_start else [])])
    print(
        "错误：未找到图形托盘程序 tabbridge-tray。\n"
        "  Debian/Ubuntu：安装本项目打包的 .deb（sudo apt install ./dist/tabbridge_0.6.0_all.deb），\n"
        "  或在源码目录构建：scripts/build_tray.sh",
        file=sys.stderr,
    )
    return 1


def main(argv: list[str] | None = None) -> int:
    prefer_libusb_backend()
    from .logging_setup import install_global_logging
    _argv = list(argv if argv is not None else sys.argv[1:])
    _is_log_like = len(_argv) >= 1 and _argv[0] in ("api", "log")
    install_global_logging(_argv, source="cli", tee_stdout=False if _is_log_like else None)
    parser = build_parser()
    raw = list(sys.argv[1:] if argv is None else argv)
    # 终端里不带参数运行 `tabbridge` -> 交互式向导；
    # 非终端（脚本/systemd）-> 日常全套 run --audio --mount
    if not raw:
        if sys.stdin.isatty() and sys.stdout.isatty():
            raw = ["wizard"]
        else:
            raw = ["run", "--audio", "--mount"]
    elif raw[0].startswith("-") and raw[0] not in ("-h", "--help", "--version"):
        raw = ["run", *raw]
    args = parser.parse_args(raw)
    try:
        if args.command == "devices":
            return _print_devices()
        if args.command == "selftest":
            return _selftest()
        if args.command == "run":
            return _run_bridge(args)
        if args.command == "mount":
            return _mount_storage(args)
        if args.command == "pair":
            return _cmd_pair(args)
        if args.command == "connect":
            return _cmd_connect(args)
        if args.command == "wifi":
            return _cmd_wifi(args)
        if args.command == "doctor":
            return _cmd_doctor(args)
        if args.command in ("wizard", "start"):
            return _cmd_wizard(args)
        if args.command in ("tray", "gui"):
            return _cmd_tray(args)
        if args.command == "api":
            from . import api
            return api.run(args.action)
        if args.command == "log":
            from .logging_setup import log_path
            path = log_path()
            print(path)
            if args.path:
                return 0
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                print("（日志文件尚未创建）")
                return 0
            for line in lines[-max(1, args.lines):]:
                print(line)
            return 0
    except KeyboardInterrupt:
        return 130
    except RuntimeError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    return 0
