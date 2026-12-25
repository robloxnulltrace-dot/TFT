#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

# Install deps
if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
if [ ! -f .venv/.deps_v2 ]; then
  .venv/bin/pip install -q --upgrade pip
  .venv/bin/pip install -q PySide6 deep-translator langdetect
  touch .venv/.deps_v2
fi

# Install app menu entry + icon
mkdir -p "$HOME/.local/share/applications" "$HOME/.local/share/icons/hicolor/256x256/apps"
cp -f assets/tft-256.png "$HOME/.local/share/icons/hicolor/256x256/apps/tft.png"
cat > "$HOME/.local/share/applications/tft.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=TFT
Comment=TF2 chat translator (auto-setup)
Exec=/bin/bash "$PWD/run.sh"
Icon=tft
Terminal=false
Categories=Game;Utility;
StartupNotify=false
DESK
chmod +x run.sh autostart.sh linux.sh || true
update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true

# Run TFT (it auto-patches TF2 Steam launch options)
exec .venv/bin/python tf2_translate.py
