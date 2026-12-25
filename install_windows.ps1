$ErrorActionPreference = "Stop"
$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RunCmd = Join-Path $AppDir "run.cmd"
$Icon = Join-Path $AppDir "assets\tft.ico"
$Wsh = New-Object -ComObject WScript.Shell

$StartMenu = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs"
$Desktop = [Environment]::GetFolderPath("Desktop")

foreach ($Base in @($StartMenu, $Desktop)) {
  $Lnk = Join-Path $Base "TFT.lnk"
  $Shortcut = $Wsh.CreateShortcut($Lnk)
  $Shortcut.TargetPath = $RunCmd
  $Shortcut.WorkingDirectory = $AppDir
  $Shortcut.WindowStyle = 7
  $Shortcut.Description = "TFT - TF2 chat translator"
  if (Test-Path $Icon) { $Shortcut.IconLocation = $Icon }
  $Shortcut.Save()
}

Write-Host "TFT installed to Start Menu and Desktop."
