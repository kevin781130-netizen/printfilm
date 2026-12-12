@echo off
setlocal
cd /d "%~dp0"
if exist "backend\.venv\Scripts\python.exe" (
  "backend\.venv\Scripts\python.exe" scripts\verify_5090.py
) else (
  python scripts\verify_5090.py
)
set "rc=%errorlevel%"
pause
exit /b %rc%
