"""Small persistent state for TabBridge (last serial, last input devices).

Path: $XDG_STATE_HOME/tabbridge/state.json (default ~/.local/state/...).
Only names/serial are stored; nothing is uploaded anywhere.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any


def state_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return Path(base) / "tabbridge" / "state.json"


def state_dir() -> Path:
    return state_path().parent


def load_state() -> dict[str, Any]:
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(state: dict[str, Any]) -> None:
    path = state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


_WIRELESS_ADDR_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}:\d{2,5}\b")


def recover_wireless_serial_from_log() -> str | None:
    """Find the most recent wireless ADB address mentioned in the logs.

    Used as a migration aid for state files created before
    ``wireless_serial`` was tracked: the global log records every bridge
    launch / connection, so the last wireless address can be recovered.
    """
    try:
        from .logging_setup import log_dir
    except Exception:
        return None
    base = log_dir() / "tabbridge.log"
    candidates = [base] + [base.with_name(f"{base.name}.{i}") for i in range(1, 6)]
    for path in candidates:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        found: str | None = None
        for line in text.splitlines():
            if "--serial " in line or "ADB 设备：" in line or "已重连无线设备" in line:
                addrs = _WIRELESS_ADDR_RE.findall(line)
                if addrs:
                    found = addrs[-1]
        if found:
            return found
    return None
