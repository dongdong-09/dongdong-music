# Create the desktop shortcut for DongDong Music (Rust backend, no console window).
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File tools\make_shortcut.ps1
# NOTE: this file stays ASCII-only on purpose (Windows PowerShell 5.1 reads .ps1 as ANSI).

$APP_DIR = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$ICON    = Join-Path $APP_DIR 'icon.ico'
$TARGET  = Join-Path $APP_DIR 'build\rust\dd-music-rs.exe'
$DESKTOP = [Environment]::GetFolderPath('Desktop')
# shortcut display name: DongDong YinYue (Chinese), built from code points so this .ps1 stays ASCII
$NAME    = [string]::Join('', [char[]]@(0x51AC, 0x51AC, 0x97F3, 0x4E50))

if (-not (Test-Path $TARGET)) { throw "Rust backend not found: $TARGET" }

$shell = New-Object -ComObject WScript.Shell
$lnkPath = Join-Path $DESKTOP ($NAME + '.lnk')
$lnk = $shell.CreateShortcut($lnkPath)
$lnk.TargetPath       = $TARGET
$lnk.Arguments        = '--root="' + $APP_DIR + '" --port=8765'
$lnk.WorkingDirectory = $APP_DIR
$lnk.IconLocation     = $ICON
$lnk.Description      = 'DongDong Music - local music player / downloader'
$lnk.WindowStyle      = 1
$lnk.Save()

$OLD = Join-Path $DESKTOP 'MusicDL.lnk'
if (Test-Path $OLD) { Remove-Item $OLD -Force }
Write-Output ("created: " + $lnkPath + "  ->  " + $TARGET + " " + $lnk.Arguments)
