@echo off
REM Double-click convenience wrapper for Windows. The real entry point is
REM scripts/start_demo.py (cross-platform). See docs/operations.md.
cd /d "%~dp0.."
uv run python scripts\start_demo.py %*
if errorlevel 1 pause
