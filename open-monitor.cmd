@echo off
cd /d "%~dp0"
where pythonw.exe >nul 2>nul
if errorlevel 1 (
  python "%~dp0monitor.py" gui
  if errorlevel 1 pause
) else (
  start "" pythonw.exe "%~dp0monitor.py" gui
)
