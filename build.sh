#!/bin/sh
# Builds Flex Discovery on Linux or macOS.
#   Linux: dist/FlexDiscovery         (GUI)   and dist/flex_discovery_cli
#   macOS: dist/FlexDiscovery.app     (GUI)   and dist/flex_discovery_cli
# Requirement: Python 3.9+ with pip (on macOS: Python from python.org).
set -e
cd "$(dirname "$0")"
python3 -m pip install --upgrade pyinstaller PySide6
if [ "$(uname)" = "Darwin" ]; then
    # macOS: an .app bundle (one-file .app bundles are deprecated by PyInstaller)
    python3 -m PyInstaller --noconfirm --onedir --windowed --name FlexDiscovery \
        --osx-bundle-identifier io.github.flexdiscovery flex_discovery.py
else
    python3 -m PyInstaller --noconfirm --onefile --windowed --name FlexDiscovery flex_discovery.py
fi
python3 -m PyInstaller --noconfirm --onefile --console --exclude-module PySide6 --name flex_discovery_cli flex_discovery.py
echo
echo "Done - see the dist/ folder."
