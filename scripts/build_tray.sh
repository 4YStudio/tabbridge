#!/usr/bin/env bash
# Build the Tauri tray client (desktop/src-tauri/target/release/tabbridge-tray).
# 需要：node + pnpm、Rust/Cargo、webkit2gtk-4.1 / gtk3 / libappindicator 开发包。
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$HERE/desktop"

if ! command -v pnpm >/dev/null 2>&1; then
    echo "错误：需要 pnpm（npm install -g pnpm 或 sudo apt install pnpm）" >&2
    exit 1
fi
if ! command -v cargo >/dev/null 2>&1; then
    echo "错误：需要 Rust/Cargo（rustup 或 sudo apt install cargo）" >&2
    exit 1
fi

pnpm install
pnpm build
cd src-tauri
cargo build --release
echo "Built $HERE/desktop/src-tauri/target/release/tabbridge-tray"
