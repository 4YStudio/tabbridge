#!/usr/bin/env bash
# Build dist/tabbridge_<version>_<arch>.deb (system-wide command + Tauri tray).
#
# Install:  sudo apt install ./dist/tabbridge_<version>_<arch>.deb
# Remove:   sudo apt remove tabbridge
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(/usr/bin/python3 -c "import sys; sys.path.insert(0, '$HERE'); import tabbridge; print(tabbridge.__version__)")"
ARCH="$(dpkg --print-architecture)"
TRAY_BIN="$HERE/desktop/src-tauri/target/release/tabbridge-tray"

# Build the tray client if the binary is missing or older than its sources.
if [ ! -x "$TRAY_BIN" ] || \
   [ -n "$(find "$HERE/desktop/src" "$HERE/desktop/public" "$HERE/desktop/src-tauri/src" \
            "$HERE/desktop/src-tauri/icons" "$HERE/desktop/src-tauri/Cargo.toml" \
            "$HERE/desktop/package.json" "$HERE/desktop/vite.config.js" \
            -newer "$TRAY_BIN" -print -quit 2>/dev/null)" ]; then
    "$HERE/scripts/build_tray.sh"
fi

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

install -d "$STAGE/DEBIAN" \
           "$STAGE/usr/bin" \
           "$STAGE/usr/lib/python3/dist-packages/tabbridge" \
           "$STAGE/usr/share/applications" \
           "$STAGE/usr/share/icons/hicolor/32x32/apps" \
           "$STAGE/usr/share/icons/hicolor/128x128/apps" \
           "$STAGE/usr/share/icons/hicolor/scalable/apps" \
           "$STAGE/usr/share/doc/tabbridge"

cp -a "$HERE/tabbridge/." "$STAGE/usr/lib/python3/dist-packages/tabbridge/"
find "$STAGE/usr/lib/python3/dist-packages/tabbridge" -name '__pycache__' -type d -prune -exec rm -rf {} +
rm -f "$STAGE/usr/lib/python3/dist-packages/tabbridge/gui.py"

cat > "$STAGE/usr/bin/tabbridge" <<'CLI'
#!/bin/sh
exec /usr/bin/python3 -m tabbridge "$@"
CLI
chmod 755 "$STAGE/usr/bin/tabbridge"
install -m 755 "$TRAY_BIN" "$STAGE/usr/bin/tabbridge-tray"

install -m 644 "$HERE/contrib/tabbridge.desktop" "$STAGE/usr/share/applications/tabbridge.desktop"
install -m 644 "$HERE/desktop/src-tauri/icons/32x32.png" \
    "$STAGE/usr/share/icons/hicolor/32x32/apps/tabbridge.png"
install -m 644 "$HERE/desktop/src-tauri/icons/128x128.png" \
    "$STAGE/usr/share/icons/hicolor/128x128/apps/tabbridge.png"
install -m 644 "$HERE/tabbridge/data/tabbridge.svg" \
    "$STAGE/usr/share/icons/hicolor/scalable/apps/tabbridge.svg"
install -m 644 "$HERE/LICENSE" "$STAGE/usr/share/doc/tabbridge/LICENSE"
install -m 644 "$HERE/NOTICE" "$STAGE/usr/share/doc/tabbridge/NOTICE"
install -m 644 "$HERE/README.md" "$STAGE/usr/share/doc/tabbridge/README.md"

cat > "$STAGE/DEBIAN/control" <<CTRL
Package: tabbridge
Version: ${VERSION}
Architecture: ${ARCH}
Depends: python3, adb, libwebkit2gtk-4.1-0, libgtk-3-0, libayatana-appindicator3-1
Recommends: python3-fuse, fuse3, wl-clipboard, pipewire-bin, pulseaudio-utils, alsa-utils, xclip, libnotify-bin
Section: utils
Priority: optional
Maintainer: TabBridge Local Packaging <root@localhost>
Description: Control an Android tablet over ADB as external keyboard/mouse
 Input bridge (UHID keyboard/mouse), text clipboard sync, optional audio
 forwarding and optional ADB FUSE mount of Android shared storage.
 Includes a Tauri system-tray desktop client with a guided setup wizard.
CTRL

mkdir -p "$HERE/dist"
OUT="$HERE/dist/tabbridge_${VERSION}_${ARCH}.deb"
dpkg-deb --root-owner-group --build "$STAGE" "$OUT"
echo "Built $OUT"
