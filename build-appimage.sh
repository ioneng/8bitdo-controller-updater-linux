#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_NAME="8BitDo_Linux_Firmware_Updater"
VERSION="0.1.0"
ARCH="x86_64"
BUILD_DIR="$PROJECT_DIR/build/appimage"
APPDIR="$BUILD_DIR/AppDir"
DIST_DIR="$PROJECT_DIR/dist"
OUT_FILE="$DIST_DIR/${APP_NAME}-${VERSION}-${ARCH}.AppImage"
TOOLS_DIR="$HOME/.cache/appimage-tools"
APPIMAGETOOL="$TOOLS_DIR/appimagetool-x86_64.AppImage"

mkdir -p "$TOOLS_DIR" "$DIST_DIR"

if [ ! -x "$APPIMAGETOOL" ]; then
    echo "Downloading appimagetool..."
    curl -fsSL -o "$APPIMAGETOOL" \
        "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage"
    chmod +x "$APPIMAGETOOL"
fi

# Locate standalone relocatable Python 3.12 managed by uv
PY_BIN="$(uv python find --managed-python 3.12 2>/dev/null || true)"
if [ -z "$PY_BIN" ]; then
    echo "Installing standalone Python 3.12 via uv..."
    uv python install 3.12
    PY_BIN="$(uv python find --managed-python 3.12)"
fi
PY_ROOT="$(cd "$(dirname "$PY_BIN")/.." && pwd)"
echo "Using standalone Python: $PY_ROOT"

rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/bin" "$APPDIR/usr/lib" "$APPDIR/usr/share/applications" "$APPDIR/usr/share/icons/hicolor/scalable/apps"

# Copy standalone Python 3.12 runtime (excluding build/test bloat)
cp -a "$PY_ROOT/bin/python3.12" "$APPDIR/usr/bin/python3.12"
ln -sf python3.12 "$APPDIR/usr/bin/python3"
cp -a "$PY_ROOT/lib/libpython3.12.so"* "$APPDIR/usr/lib/" 2>/dev/null || true
cp -a "$PY_ROOT/lib/python3.12" "$APPDIR/usr/lib/python3.12"

# Remove large unused stdlib components
rm -rf \
    "$APPDIR/usr/lib/python3.12/test" \
    "$APPDIR/usr/lib/python3.12/tkinter" \
    "$APPDIR/usr/lib/python3.12/idlelib" \
    "$APPDIR/usr/lib/python3.12/turtledemo" \
    "$APPDIR/usr/lib/python3.12/ensurepip" \
    "$APPDIR/usr/lib/python3.12/config-3.12-"*

# Install PyQt6 and this package directly into bundled Python site-packages
SITE_PKGS="$APPDIR/usr/lib/python3.12/site-packages"
mkdir -p "$SITE_PKGS"
uv pip install \
    --python "$APPDIR/usr/bin/python3.12" \
    --target "$SITE_PKGS" \
    --no-compile \
    "PyQt6>=6.5"

# Copy package source cleanly
cp -a "$PROJECT_DIR/eightbitdo_updater" "$SITE_PKGS/eightbitdo_updater"

# Strip unused giant Qt6 modules to keep AppImage compact while preserving Widgets/Wayland/XCB/SVG
QT6_DIR="$SITE_PKGS/PyQt6/Qt6"
if [ -d "$QT6_DIR" ]; then
    rm -rf \
        "$QT6_DIR/qml" \
        "$QT6_DIR/translations" \
        "$QT6_DIR/plugins/sqldrivers" \
        "$QT6_DIR/plugins/multimedia" \
        "$QT6_DIR/plugins/position" \
        "$QT6_DIR/plugins/sensors" \
        "$QT6_DIR/plugins/texttospeech" \
        "$QT6_DIR/plugins/geoservices" \
        "$QT6_DIR/plugins/sceneparsers" \
        "$QT6_DIR/plugins/renderers" \
        "$QT6_DIR/plugins/webview"
    for mod in Qml Quick Designer Multimedia Pdf Sql Test Sensors SerialPort Bluetooth Nfc Positioning RemoteObjects TextToSpeech WebChannel WebSockets SpatialAudio Help ShaderTools StateMachine; do
        rm -f "$QT6_DIR/lib/libQt6${mod}"*.so* "$SITE_PKGS/PyQt6/Qt${mod}"*.so "$SITE_PKGS/PyQt6/Qt${mod}"*.pyi 2>/dev/null || true
    done
fi
find "$APPDIR" -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
find "$SITE_PKGS/PyQt6" -name "*.pyi" -delete 2>/dev/null || true

# Write AppRun (supports both double-click GUI and full CLI arguments)
cat > "$APPDIR/AppRun" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
HERE="$(dirname "$(readlink -f "${0}")")"

# Isolate bundled Python and PyQt6 from host Qt/Python environment
unset PYTHONHOME PYTHONPATH PYTHONSTARTUP
unset QT_PLUGIN_PATH QT_QPA_PLATFORM_PLUGIN_PATH QML2_IMPORT_PATH
export PYTHONNOUSERSITE=1
export LD_LIBRARY_PATH="$HERE/usr/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

exec "$HERE/usr/bin/python3.12" -m eightbitdo_updater.cli "$@"
EOF
chmod +x "$APPDIR/AppRun"

# Desktop entry and 256x256 PNG + SVG icon (AppImage spec requires PNG .DirIcon)
cp "$PROJECT_DIR/assets/8bitdo-fw-updater.svg" "$APPDIR/usr/share/icons/hicolor/scalable/apps/8bitdo-fw-updater.svg"
QT_QPA_PLATFORM=offscreen LD_LIBRARY_PATH="$APPDIR/usr/lib" "$APPDIR/usr/bin/python3.12" -c "
import sys
sys.path.insert(0, '$SITE_PKGS')
from PyQt6.QtWidgets import QApplication
from PyQt6.QtGui import QIcon
app = QApplication([])
pm = QIcon('$PROJECT_DIR/assets/8bitdo-fw-updater.svg').pixmap(256, 256)
assert not pm.isNull()
pm.save('$APPDIR/8bitdo-fw-updater.png', 'PNG')
"
cp "$APPDIR/8bitdo-fw-updater.png" "$APPDIR/.DirIcon"

cat > "$APPDIR/8bitdo-fw-updater.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=8BitDo Linux Firmware Updater
Comment=Native Linux firmware updater for 8BitDo controllers and receivers
Exec=AppRun
Icon=8bitdo-fw-updater
Terminal=false
Categories=Utility;Settings;HardwareSettings;
EOF
cp "$APPDIR/8bitdo-fw-updater.desktop" "$APPDIR/usr/share/applications/8bitdo-fw-updater.desktop"

# Build AppImage
rm -f "$OUT_FILE"
ARCH="$ARCH" "$APPIMAGETOOL" "$APPDIR" "$OUT_FILE"
chmod +x "$OUT_FILE"
rm -rf "$BUILD_DIR"
ls -lh "$OUT_FILE"
