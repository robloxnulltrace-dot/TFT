@echo off
cd /d "%~dp0"
powershell -NoProfile -Command "try { $p=Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' or Name='python.exe'\" | Where-Object { $_.CommandLine -match 'tf2_translate\.py' }; if($p){ exit 0 } else { exit 1 } } catch { exit 1 }" >NUL 2>NUL
if %ERRORLEVEL%==0 exit /b 0
if exist .venv\Scripts\pythonw.exe (
  start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0tf2_translate.py"
) else (
  start "" cmd /c "%~dp0run.cmd"
)
exit /b 0
