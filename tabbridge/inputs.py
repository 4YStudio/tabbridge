"""Choose keyboard/mouse devices: explicit, cached, or probed automatically."""

from __future__ import annotations

from typing import Callable, Iterable

from . import evdev


def _describe(devs: Iterable[evdev.DeviceInfo]) -> str:
    return ", ".join(f"{d.path} ({d.name})" for d in devs)


def _with_remote(
    infos: list[evdev.DeviceInfo],
    selected: list[evdev.DeviceInfo],
    kind: str,
) -> list[evdev.DeviceInfo]:
    """Append RustDesk-style remote virtual input devices to a selection."""
    existing = {d.path for d in selected}
    extras = [
        d for d in evdev.remote_input_candidates(infos, kind)
        if d.path not in existing
    ]
    return list(selected) + extras


def auto_device_lists(
    infos: list[evdev.DeviceInfo],
) -> tuple[list[evdev.DeviceInfo], list[evdev.DeviceInfo]]:
    """All real mice/keyboards plus remote-control virtual input devices.

    We deliberately include every physical candidate instead of only the
    remembered one: multiple keyboards/mice are often connected at once (e.g.
    a 2.4G receiver that stays plugged in while the actual typing happens on a
    USB keyboard), and a stale remembered device meant events from the active
    keyboard were neither read nor grabbed in tablet mode.
    """
    mice = [
        d for d in evdev.real_candidates(infos, "mouse")
        if not evdev.is_virtual_device(d)
    ]
    keyboards = [
        d for d in evdev.real_candidates(infos, "keyboard")
        if not evdev.is_virtual_device(d)
    ]
    return (
        _with_remote(infos, mice, "mouse"),
        _with_remote(infos, keyboards, "keyboard"),
    )


def select_input_devices(
    infos: list[evdev.DeviceInfo],
    state: dict,
    mouse_args: Iterable[str] | None = None,
    keyboard_args: Iterable[str] | None = None,
    probe_seconds: float = 2.0,
    rediscover: bool = False,
    log: Callable[[str], None] = print,
) -> tuple[list[evdev.DeviceInfo], list[evdev.DeviceInfo]]:
    """Resolve input devices.

    Explicit ``--mouse`` / ``--keyboard`` arguments restrict a kind to the
    given devices. Otherwise all physical mice/keyboards are selected, plus
    RustDesk-style remote virtual input devices. ``state`` (saved names),
    ``probe_seconds`` and ``rediscover`` remain accepted for compatibility but
    no longer restrict auto-selection.
    """
    auto_mice, auto_keyboards = auto_device_lists(infos)

    if mouse_args:
        mouse = _with_remote(
            infos, evdev.resolve_device_args(mouse_args, infos, "mouse"), "mouse"
        )
    else:
        mouse = auto_mice
        if not mouse:
            mouse = evdev.resolve_device_args(None, infos, "mouse")
        log(f"自动纳入全部鼠标（含远程虚拟鼠标）：{_describe(mouse)}")

    if keyboard_args:
        keyboard = _with_remote(
            infos,
            evdev.resolve_device_args(keyboard_args, infos, "keyboard"),
            "keyboard",
        )
    else:
        keyboard = auto_keyboards
        if not keyboard:
            keyboard = evdev.resolve_device_args(None, infos, "keyboard")
        log(f"自动纳入全部键盘（含远程虚拟键盘）：{_describe(keyboard)}")

    return mouse, keyboard
