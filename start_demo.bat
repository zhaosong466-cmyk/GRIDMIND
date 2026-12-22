@echo off
rem GRIDMIND preview - synthetic demo telemetry + local mock replies (no API cost).
rem Demo mode is runtime-only and is not saved into your real settings.
cd /d "%~dp0"
start "" ".venv\Scripts\pythonw.exe" -m pitwall.main --demo --mock-ai
