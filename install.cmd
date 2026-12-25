@echo off
setlocal
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_windows.ps1"
if errorlevel 1 (
  echo Install failed.
  pause
  exit /b 1
)
echo Installed. Launch TFT from Start Menu/Desktop.
pause
