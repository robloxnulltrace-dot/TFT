#!/usr/bin/env bash
# Launcher for TF2 Chat Translator (Bazzite / Linux)
cd "$(dirname "$0")" || exit 1

if [ ! -d .venv ]; then
    python3 -m venv .venv || { echo "python3 venv failed"; exit 1; }
fi

if [ ! -f .venv/.deps_v2 ]; then
    .venv/bin/pip install -q --upgrade pip
    .venv/bin/pip install -q PySide6 deep-translator langdetect && touch .venv/.deps_v2
fi

# Optional: put your in-game name here so your own messages aren't translated
# export TF2_MY_NAME="YourName"

exec .venv/bin/python tf2_translate.py
