@echo off
setlocal
cd /d "%~dp0"

if not exist .venv\Scripts\python.exe (
  where py >NUL 2>NUL && (py -3 -m venv .venv) || (python -m venv .venv)
)
if not exist .venv\.deps_v2 (
  .venv\Scripts\python.exe -m pip install --upgrade pip
  .venv\Scripts\python.exe -m pip install PySide6 deep-translator langdetect
  echo ok> .venv\.deps_v2
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_windows.ps1"

start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0tf2_translate.py"
exit /b 0
