#!/usr/bin/env bash
# Auto-start TF2 Translate when TF2 launches (called from Steam launch options).
# Idempotent: exits if already running.
cd "$(dirname "$0")" || exit 0
if pgrep -af "tf2_translate.py" >/dev/null 2>&1; then
  exit 0
fi
nohup bash ./run.sh >/tmp/tf2-translate-autostart.log 2>&1 &
disown 2>/dev/null || true
exit 0
