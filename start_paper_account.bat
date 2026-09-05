@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" paper_account.py --watch --interval-seconds 5
) else (
  python paper_account.py --watch --interval-seconds 5
)
pause
