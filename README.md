# TFT (TF2 Translate)

TFT is a small desktop app that watches Team Fortress 2 chat, translates it, and sends the translation to TF2 party chat through RCON.

## Features

- Translates TF2 chat to the language you pick (tray menu).
- Sends translated messages as `[TR] Name: ...` to party chat.
- Auto-setup on start:
  - patches TF2 Steam launch options (`-condebug -usercon` + local RCON args)
  - preserves your existing TF2 launch options
  - re-applies after Steam closes (Steam can overwrite launch options)
  - downloads/checks recommended Ollama model (`qwen3:1.7b`) when using Ollama backend
- RCON auto-detect: tries `127.0.0.1:40434`, `127.0.0.1:27015`, then detected LAN IPs (fixes TF2 builds that bind client port to LAN interface).
- Tray app with console/status window and Undertale-style UI.

## Requirements

- Team Fortress 2 (Steam)
- Python 3.10+ (3.11+ recommended)
- Linux or Windows
- Ollama (optional, for local model backend) or Google Translate backend

Python deps:

```bash
pip install -r requirements.txt
```

## Run once (Linux)

```bash
./install.sh
```

Then launch **TFT** from your app menu once. It auto-installs Python deps (venv), patches TF2 Steam launch options, watches Steam to reapply them, and starts translating.

You can also run directly:

```bash
./run.sh
```

### Windows

Double-click `install.cmd` once. It creates Start Menu + Desktop shortcuts to TFT.

Then launch **TFT** once. It auto-creates `.venv`/deps, patches TF2 Steam launch options, and auto-starts with TF2 via the injected Steam hook.

You can also run directly with `run.cmd`.

## TF2 setup (automatic)

TFT auto-applies the required TF2 launch options on startup. If Steam is running, it may need one Steam restart for options to stick (use tray action **Apply TF2 launch options (restart Steam)**).

Injected options include:

```text
-condebug -usercon +net_start +ip 127.0.0.1 +hostport 40434 +rcon_password tf2translate +sv_rcon_whitelist_address 127.0.0.1
```

TFT also installs an autostart hook in TF2 launch options so TFT starts when TF2 launches.

## Ollama

For local translation:

1. Install/start Ollama.
2. Start TFT.
3. Use tray menu: Backend -> Ollama, then Download/switch model.

Default recommended model: `qwen3:1.7b`.

## Files

- `tf2_translate.py` - main app
- `run.sh` / `run.cmd` - launchers
- `autostart.sh` / `autostart.cmd` - Steam launch hook
- `assets/` - app icons
- `data/` - local config (created at runtime)

## Packaging (optional)

Example PyInstaller build (run inside venv with deps installed):

```bash
pip install pyinstaller
pyinstaller --noconfirm --windowed --name TFT --icon assets/tft.ico --add-data "assets:assets" --add-data "PressStart2P.ttf:." tf2_translate.py
```

On Windows use `;` instead of `:` in `--add-data`.

## License

MIT (add a LICENSE file if you want to publish under MIT on GitHub).
