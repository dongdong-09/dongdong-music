@echo off
setlocal
rem DongDong Music - launch the Rust desktop backend in the background.
set "ROOT=%~dp0"
set "EXE=%ROOT%build\rust\dd-music-rs.exe"
if not exist "%EXE%" (
  echo dd-music-rs.exe was not found. Rebuild the rust-backend first.
  pause
  exit /b 1
)
start "" /D "%ROOT%" "%EXE%" --root="%ROOT%." --port=8765 %*
exit /b 0
