#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
APPDIR="$(pwd)"
mkdir -p "$HOME/.local/share/applications" "$HOME/.local/share/icons/hicolor/256x256/apps"
cp -f assets/tft-256.png "$HOME/.local/share/icons/hicolor/256x256/apps/tft.png"

EXEC="/bin/bash \"$APPDIR/run.sh\""
if [ -x "$APPDIR/dist/TFT/TFT" ]; then
  EXEC="$APPDIR/dist/TFT/TFT"
fi

cat > "$HOME/.local/share/applications/tft.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=TFT
Comment=TF2 chat translator (auto-setup)
Exec=$EXEC
Icon=tft
Terminal=false
Categories=Game;Utility;
StartupNotify=false
DESK
chmod +x "$APPDIR/run.sh" "$APPDIR/autostart.sh" "$APPDIR/install.sh" || true
update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true
echo "Installed. Run TFT from your app menu once; it will auto-setup TF2 launch options."
