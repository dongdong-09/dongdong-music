# Create the desktop shortcut for DongDong Music (pythonw.exe + app.py, no console window).
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File tools\make_shortcut.ps1
# NOTE: this file stays ASCII-only on purpose (Windows PowerShell 5.1 reads .ps1 as ANSI).

$APP_DIR = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$PYW     = 'C:\Users\wzq07\AppData\Local\Python\pythoncore-3.15-64\pythonw.exe'
$ICON    = Join-Path $APP_DIR 'icon.ico'
$TARGET  = Join-Path $APP_DIR 'app.py'
$DESKTOP = [Environment]::GetFolderPath('Desktop')
# shortcut display name: DongDong YinYue (Chinese), built from code points so this .ps1 stays ASCII
$NAME    = [string]::Join('', [char[]]@(0x51AC, 0x51AC, 0x97F3, 0x4E50))

if (-not (Test-Path $PYW)) { throw "pythonw.exe not found: $PYW" }
if (-not (Test-Path $TARGET)) { throw "app.py not found: $TARGET" }

$shell = New-Object -ComObject WScript.Shell
$lnkPath = Join-Path $DESKTOP ($NAME + '.lnk')
$lnk = $shell.CreateShortcut($lnkPath)
$lnk.TargetPath       = $PYW
$lnk.Arguments        = '"' + $TARGET + '"'
$lnk.WorkingDirectory = $APP_DIR
$lnk.IconLocation     = $ICON
$lnk.Description      = 'DongDong Music - local music player / downloader'
$lnk.WindowStyle      = 1
$lnk.Save()

$OLD = Join-Path $DESKTOP 'MusicDL.lnk'
if (Test-Path $OLD) { Remove-Item $OLD -Force }
Write-Output ("created: " + $lnkPath + "  ->  " + $PYW + " " + $TARGET)