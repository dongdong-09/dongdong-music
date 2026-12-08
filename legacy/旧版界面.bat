@echo off
rem 旧版 Tkinter 界面 (备用)
setlocal
set "APP_DIR=%~dp0"
set "PYW=C:\Users\wzq07\AppData\Local\Python\pythoncore-3.15-64\pythonw.exe"
if not exist "%PYW%" set "PYW=pythonw"
start "" /D "%APP_DIR%.." "%PYW%" "%APP_DIR%MusicDL-tk.pyw"
exit /b 0
