@echo off
rem GRIDMIND launcher - normal mode: real API settings + real F1 25 UDP telemetry
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo GRIDMIND runtime is missing. Please read README.md.
  pause
  exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -m pitwall.main %*
