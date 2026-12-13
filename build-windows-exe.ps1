# Rebuild standalone Windows ArcDSP.exe (no console window, with ArcDSP icon & presets)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

& "$root\.venv\Scripts\pyinstaller.exe" --noconfirm --clean --onedir --windowed `
  --name ArcDSP `
  --icon "$root\assets\icon.ico" `
  --distpath "$root\dist-windows" `
  --workpath "$root\build\pyinstaller" `
  --specpath "$root\build\pyinstaller" `
  --add-data "$root\assets;assets" `
  --add-data "$root\arylic_dsp\certs;arylic_dsp\certs" `
  --collect-all flet_desktop `
  --collect-all flet `
  --collect-all _sounddevice_data `
  --hidden-import hid `
  --exclude-module PySide6 `
  --exclude-module tkinter `
  "$root\main.py"

New-Item -ItemType Directory -Force -Path "$root\dist-windows\ArcDSP\presets" | Out-Null
Copy-Item "$root\presets\*.json" "$root\dist-windows\ArcDSP\presets\" -Force -ErrorAction SilentlyContinue
Write-Host "Gotowe: $root\dist-windows\ArcDSP\ArcDSP.exe"
