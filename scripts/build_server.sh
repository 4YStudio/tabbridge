#!/usr/bin/env bash
# Rebuild android/scrcpy-server from a scrcpy source checkout.
#
# Usage: scripts/build_server.sh [path-to-scrcpy-checkout]
#   SCRCPY_DIR (default: ~/scrcpy)
#   ANDROID_HOME (default: ~/Android/Sdk)
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRCPY_DIR="${1:-${SCRCPY_DIR:-$HOME/scrcpy}}"
ANDROID_HOME="${ANDROID_HOME:-$HOME/Android/Sdk}"
export ANDROID_HOME

if [[ ! -x "$SCRCPY_DIR/server/build_without_gradle.sh" && ! -f "$SCRCPY_DIR/server/build_without_gradle.sh" ]]; then
  echo "scrcpy checkout not found at $SCRCPY_DIR" >&2
  exit 1
fi

BUILD_DIR="$(mktemp -d)"
trap 'rm -rf "$BUILD_DIR"' EXIT

(
  cd "$SCRCPY_DIR"
  BUILD_DIR="$BUILD_DIR" bash server/build_without_gradle.sh
)

mkdir -p "$HERE/tabbridge/data"
cp "$BUILD_DIR/scrcpy-server" "$HERE/tabbridge/data/scrcpy-server"
chmod 644 "$HERE/tabbridge/data/scrcpy-server"
echo "Updated $HERE/tabbridge/data/scrcpy-server"
