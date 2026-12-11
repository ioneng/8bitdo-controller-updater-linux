#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="$HOME/.local/bin"
APP_DIR="$HOME/.local/share/applications"

mkdir -p "$BIN_DIR" "$APP_DIR"
chmod +x "$PROJECT_DIR/8bitdo-fw-updater"
ln -sf "$PROJECT_DIR/8bitdo-fw-updater" "$BIN_DIR/8bitdo-fw-updater"

cat > "$APP_DIR/8bitdo-fw-updater.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=8BitDo Linux Firmware Updater
Comment=Native Linux firmware updater for 8BitDo controllers and receivers
Exec=$BIN_DIR/8bitdo-fw-updater gui
Icon=input-gaming
Terminal=false
Categories=Utility;Settings;HardwareSettings;
Keywords=8bitdo;controller;gamepad;firmware;updater;
EOF

echo "Installed CLI/GUI launcher: $BIN_DIR/8bitdo-fw-updater"
echo "Installed desktop entry:    $APP_DIR/8bitdo-fw-updater.desktop"
