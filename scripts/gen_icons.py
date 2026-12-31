#!/usr/bin/python3
"""Generate the TabBridge app logo and tray state icons.

Renders SVG with librsvg (python3-gi + pycairo) to crisp PNGs:
  desktop/src-tauri/icons/{icon,32x32,128x128,128x128@2x}.png
  desktop/src-tauri/icons/tray-{stopped,starting,host,tablet,error}.png
  desktop/public/icon.png
  tabbridge/data/tabbridge.svg
"""
from __future__ import annotations

import os
from pathlib import Path

import cairo
import gi

gi.require_version("Rsvg", "2.0")
from gi.repository import Rsvg  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
ICONS = ROOT / "desktop" / "src-tauri" / "icons"
PUBLIC = ROOT / "desktop" / "public"
DATA = ROOT / "tabbridge" / "data"

APP_SVG = """\
<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 512 512">
  <defs>
    <linearGradient id="bg" x1="0.12" y1="0.04" x2="0.88" y2="0.96">
      <stop offset="0" stop-color="#6aa8ff"/>
      <stop offset="0.46" stop-color="#3b82f6"/>
      <stop offset="1" stop-color="#1851c4"/>
    </linearGradient>
    <radialGradient id="glow" cx="0.26" cy="0.14" r="0.78">
      <stop offset="0" stop-color="#ffffff" stop-opacity="0.36"/>
      <stop offset="0.5" stop-color="#ffffff" stop-opacity="0.06"/>
      <stop offset="1" stop-color="#ffffff" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="glyph" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#ffffff"/>
      <stop offset="1" stop-color="#eaf2ff"/>
    </linearGradient>
    <mask id="glyphMask" maskUnits="userSpaceOnUse" x="0" y="0" width="512" height="512">
      <rect width="512" height="512" fill="black"/>
      <!-- mouse body -->
      <rect x="188" y="80" width="136" height="200" rx="68" fill="white"/>
      <!-- keyboard body -->
      <rect x="102" y="296" width="308" height="136" rx="36" fill="white"/>
      <!-- mouse top split line -->
      <rect x="251" y="80" width="10" height="56" rx="5" fill="black"/>
      <!-- mouse wheel recess + wheel -->
      <rect x="236" y="124" width="40" height="66" rx="20" fill="black"/>
      <rect x="246" y="133" width="20" height="48" rx="10" fill="white"/>
      <!-- keyboard keys -->
      <rect x="136" y="328" width="51" height="37" rx="10" fill="black"/>
      <rect x="199" y="328" width="51" height="37" rx="10" fill="black"/>
      <rect x="262" y="328" width="51" height="37" rx="10" fill="black"/>
      <rect x="325" y="328" width="51" height="37" rx="10" fill="black"/>
      <rect x="184" y="379" width="144" height="28" rx="14" fill="black"/>
    </mask>
  </defs>
  <rect x="28" y="28" width="456" height="456" rx="122" fill="url(#bg)"/>
  <rect x="28" y="28" width="456" height="456" rx="122" fill="url(#glow)"/>
  <rect x="32.5" y="32.5" width="447" height="447" rx="118" fill="none"
        stroke="#ffffff" stroke-opacity="0.24" stroke-width="3"/>
  <!-- soft ink shadow under the glyph -->
  <g transform="translate(0 9)" opacity="0.16">
    <rect width="512" height="512" fill="#08245c" mask="url(#glyphMask)"/>
  </g>
  <rect width="512" height="512" fill="url(#glyph)" mask="url(#glyphMask)"/>
</svg>
"""

TRAY_STATES = {
    "stopped": ("#9aa5b5", "#7a8697", "#5b6678"),
    "starting": ("#f6bf45", "#e3a008", "#bf7f00"),
    "host": ("#52c47c", "#2fa45a", "#1c7a3f"),
    "tablet": ("#6aa8ff", "#3b82f6", "#1d58c8"),
    "error": ("#f07474", "#d64545", "#a92c2c"),
}

TRAY_SVG = """\
<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 64 64">
  <defs>
    <linearGradient id="bg" x1="0.1" y1="0.05" x2="0.9" y2="0.95">
      <stop offset="0" stop-color="{c0}"/>
      <stop offset="0.52" stop-color="{c1}"/>
      <stop offset="1" stop-color="{c2}"/>
    </linearGradient>
    <radialGradient id="glow" cx="0.28" cy="0.16" r="0.75">
      <stop offset="0" stop-color="#ffffff" stop-opacity="0.38"/>
      <stop offset="0.55" stop-color="#ffffff" stop-opacity="0.05"/>
      <stop offset="1" stop-color="#ffffff" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="glyph" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#ffffff"/>
      <stop offset="1" stop-color="#f1f6ff"/>
    </linearGradient>
    <mask id="m" maskUnits="userSpaceOnUse" x="0" y="0" width="64" height="64">
      <rect width="64" height="64" fill="black"/>
      <rect x="23.5" y="8.5" width="17" height="24" rx="8.5" fill="white"/>
      <rect x="12" y="36" width="40" height="18" rx="5" fill="white"/>
      <rect x="30.2" y="13" width="3.6" height="6.6" rx="1.8" fill="black"/>
      <rect x="17.5" y="40.5" width="6.5" height="4.8" rx="1.5" fill="black"/>
      <rect x="28.75" y="40.5" width="6.5" height="4.8" rx="1.5" fill="black"/>
      <rect x="40" y="40.5" width="6.5" height="4.8" rx="1.5" fill="black"/>
      <rect x="23" y="47.6" width="18" height="3.6" rx="1.8" fill="black"/>
    </mask>
  </defs>
  <circle cx="32" cy="32" r="30" fill="url(#bg)"/>
  <circle cx="32" cy="32" r="30" fill="url(#glow)"/>
  <circle cx="32" cy="32" r="29" fill="none" stroke="#ffffff" stroke-opacity="0.30" stroke-width="1.4"/>
  <g transform="translate(0 1.2)" opacity="0.15">
    <rect width="64" height="64" fill="#172033" mask="url(#m)"/>
  </g>
  <rect width="64" height="64" fill="url(#glyph)" mask="url(#m)"/>
</svg>
"""


def render(svg: str, out: Path, size: int) -> None:
    handle = Rsvg.Handle.new_from_data(svg.encode("utf-8"))
    dim = handle.get_dimensions()
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
    ctx = cairo.Context(surface)
    scale = min(size / dim.width, size / dim.height)
    ctx.scale(scale, scale)
    handle.render_cairo(ctx)
    surface.write_to_png(str(out))


def main() -> None:
    ICONS.mkdir(parents=True, exist_ok=True)
    PUBLIC.mkdir(parents=True, exist_ok=True)
    DATA.mkdir(parents=True, exist_ok=True)

    (ICONS / "app-icon.svg").write_text(APP_SVG, encoding="utf-8")
    (DATA / "tabbridge.svg").write_text(APP_SVG, encoding="utf-8")

    render(APP_SVG, ICONS / "icon.png", 512)
    render(APP_SVG, ICONS / "128x128@2x.png", 256)
    render(APP_SVG, ICONS / "128x128.png", 128)
    render(APP_SVG, ICONS / "32x32.png", 32)
    render(APP_SVG, PUBLIC / "icon.png", 256)

    for state, colors in TRAY_STATES.items():
        svg = TRAY_SVG.format(c0=colors[0], c1=colors[1], c2=colors[2])
        render(svg, ICONS / f"tray-{state}.png", 64)

    print("Icons generated:")
    for path in sorted(ICONS.glob("*.png")) + [PUBLIC / "icon.png"]:
        print(f"  {path.relative_to(ROOT)} ({path.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
