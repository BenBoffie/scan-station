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
  --distpath dist --workpath build --specpath build \
  desktop.py
echo "Built: $(pwd)/dist/Scan Station.app"
