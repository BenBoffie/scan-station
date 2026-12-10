#!/bin/zsh
# Build "Scan Station.app" into dist/. Needs the project's .venv (see README).
set -e
cd "${0:A:h}/.."
.venv/bin/python packaging/make_icon.py
mkdir -p build
.venv/bin/python tools/third_party_licences.py build/THIRD_PARTY_LICENSES.txt
.venv/bin/pyinstaller --noconfirm --clean --windowed \
  --name "Scan Station" \
  --icon "$(pwd)/packaging/ScanStation.icns" \
  --osx-bundle-identifier io.github.benboffie.scanstation \
  --add-data "$(pwd)/static:static" \
  --add-data "$(pwd)/config.json:." \
  --add-data "$(pwd)/build/THIRD_PARTY_LICENSES.txt:." \
  --add-data "$(pwd)/LICENSE:." \
  --add-data "$(pwd)/VERSION:." \
  --distpath dist --workpath build --specpath build \
  desktop.py
# Version from the VERSION file, so About Scan Station shows it; then sign again after the change.
VERSION="$(tr -d '[:space:]' < VERSION)"
PLIST="dist/Scan Station.app/Contents/Info.plist"
for KEY in CFBundleShortVersionString CFBundleVersion; do
  /usr/libexec/PlistBuddy -c "Delete :$KEY" "$PLIST" 2>/dev/null || true
  /usr/libexec/PlistBuddy -c "Add :$KEY string $VERSION" "$PLIST"
done
codesign --force --deep --sign - "dist/Scan Station.app"
echo "Built: $(pwd)/dist/Scan Station.app (version $VERSION)"
