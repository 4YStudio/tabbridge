"""Shared configuration profile (used by the terminal wizard and the tray GUI).

Stored in ``state.json`` under ``wizard_profile`` so that the command line
wizard and the tray UI edit exactly the same configuration.
"""

from __future__ import annotations

import os

from .keymap import KEY_NAME_TO_CODE

_DEFAULT_PROFILE = {
    "audio": True,
    "mount": True,
    "clipboard": True,
    "mountpoint": os.path.expanduser("~/tablet"),
    "audio_latency_ms": 50,
    "audio_volume": 1.0,
    "audio_target": None,
    "toggle_key": "KEY_INSERT",
    "toggle_mouse_button": "forward",
    "edge_monitor": None,
    "edge_side": "right",
    "mouse_scale": 1.0,
    "mouse_hz": 125.0,
    "tether": False,
    "probe_seconds": 2.0,
}

_PROFILE_PRESETS = [
    ("daily", "日常全套：键鼠 + 剪贴板 + 音频 + 挂载 ~/tablet", {}),
    ("office", "办公/传文件：键鼠 + 剪贴板 + 挂载（不转发音频）",
     {"audio": False}),
    ("media", "影音娱乐：键鼠 + 剪贴板 + 音频（40ms）+ 挂载",
     {"audio": True, "audio_latency_ms": 40}),
    ("light", "轻量键鼠：键鼠 + 剪贴板（不音频、不挂载）",
     {"audio": False, "mount": False}),
]

_MOUSE_BUTTON_LABELS = {
    "forward": "鼠标前进侧键",
    "back": "鼠标后退侧键",
    "both": "鼠标两个侧键",
    "none": "禁用鼠标侧键",
}

EDGE_SIDE_LABELS = {
    "right": "右边",
    "left": "左边",
    "top": "上边",
    "bottom": "下边",
}


def normalize_profile(data) -> dict:
    p = dict(_DEFAULT_PROFILE)
    if isinstance(data, dict):
        for k in p:
            if k in data:
                p[k] = data[k]
    p["audio"] = bool(p["audio"])
    p["mount"] = bool(p["mount"])
    p["clipboard"] = bool(p["clipboard"])
    p["tether"] = bool(p.get("tether", False))
    if p.get("toggle_mouse_button") not in _MOUSE_BUTTON_LABELS:
        p["toggle_mouse_button"] = "forward"
    if p.get("edge_side") not in EDGE_SIDE_LABELS:
        p["edge_side"] = "right"
    if p.get("toggle_key") not in KEY_NAME_TO_CODE:
        p["toggle_key"] = "KEY_INSERT"
    try:
        p["audio_latency_ms"] = max(20, int(p["audio_latency_ms"]))
    except (TypeError, ValueError):
        p["audio_latency_ms"] = 50
    try:
        p["audio_volume"] = min(4.0, max(0.1, float(p["audio_volume"])))
    except (TypeError, ValueError):
        p["audio_volume"] = 1.0
    target = p.get("audio_target")
    p["audio_target"] = str(target).strip() if target else None
    try:
        p["mouse_scale"] = float(p["mouse_scale"])
    except (TypeError, ValueError):
        p["mouse_scale"] = 1.0
    try:
        hz = float(p.get("mouse_hz", 125.0))
        p["mouse_hz"] = 0.0 if hz <= 0 else max(30.0, min(1000.0, hz))
    except (TypeError, ValueError):
        p["mouse_hz"] = 125.0
    try:
        p["probe_seconds"] = max(0.0, float(p["probe_seconds"]))
    except (TypeError, ValueError):
        p["probe_seconds"] = 2.0
    p["mountpoint"] = os.path.expanduser(str(p.get("mountpoint") or "~/tablet"))
    if p.get("edge_monitor") in ("", None):
        p["edge_monitor"] = None
    return p


def profile_summary(p: dict) -> str:
    parts = [f"剪贴板：{'开' if p['clipboard'] else '关'}"]
    if p["audio"]:
        extra = f"延迟 {p['audio_latency_ms']}ms，音量 x{p['audio_volume']:g}"
        if p.get("audio_target"):
            extra += f"，输出 {p['audio_target']}"
        parts.append(f"音频：开（{extra}）")
    else:
        parts.append("音频：关")
    if p["mount"]:
        parts.append(f"存储挂载：{p['mountpoint']}")
    else:
        parts.append("存储挂载：关")
    if p.get("tether"):
        parts.append("网络共享：开")
    parts.append(f"键盘切换：{p['toggle_key']} / {_MOUSE_BUTTON_LABELS[p['toggle_mouse_button']]}")
    if p.get("edge_monitor"):
        side_zh = {"right": "右", "left": "左", "top": "上", "bottom": "下"}.get(
            p["edge_side"], p["edge_side"]
        )
        parts.append(f"边缘穿越：{p['edge_monitor']} {side_zh}边缘")
    return "；".join(parts)
