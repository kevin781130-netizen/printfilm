@echo off
setlocal EnableExtensions DisableDelayedExpansion
title PRINTFILM UAT
cd /d "%~dp0"
if errorlevel 1 goto root_failed

if not exist ".work/real-machine/engines/start_engine_uat_comfy.sh" goto portable

rem Use Git for Windows Bash, never the Windows WSL bash.exe shim.
set "GIT_BASH="
if exist "%ProgramFiles%\Git\bin\bash.exe" set "GIT_BASH=%ProgramFiles%\Git\bin\bash.exe"
if not defined GIT_BASH if exist "%ProgramW6432%\Git\bin\bash.exe" set "GIT_BASH=%ProgramW6432%\Git\bin\bash.exe"
if not defined GIT_BASH if exist "%LOCALAPPDATA%\Programs\Git\bin\bash.exe" set "GIT_BASH=%LOCALAPPDATA%\Programs\Git\bin\bash.exe"
if not defined GIT_BASH goto bash_missing

set "UAT_SCRIPT=.work/real-machine/engines/start_engine_uat_comfy.sh"

rem Existing product switches: show Studio, pause background task consumption.
rem Pending crash-era tasks must not trigger inference when the user opens UAT.
set "PRINTFILM_STUDIO_ENABLED=true"
set "TASK_RUNTIME_ENABLED=false"
echo PRINTFILM UAT - background generation is PAUSED.
echo Existing queued tasks will not be dispatched by this API process.
echo Starting the existing UAT launcher. No tests or generation are requested.
echo Already running services or occupied ports cause the launcher to refuse startup.
echo.
"%GIT_BASH%" --noprofile --norc "%UAT_SCRIPT%" start
set "UAT_EXIT=%ERRORLEVEL%"
echo.
if not "%UAT_EXIT%"=="0" goto startup_failed
echo [OK] PRINTFILM UAT services started. Task runtime remains paused.
call :addresses
echo.
echo Logs: %CD%\.work\real-machine\engines\logs-comfy
echo Existing status command, from this project root:
echo   "%GIT_BASH%" --noprofile --norc "%UAT_SCRIPT%" status
echo Existing stop command, from this project root:
echo   "%GIT_BASH%" --noprofile --norc "%UAT_SCRIPT%" stop
echo.
echo Closing this window does not stop the services. Use the stop command above.
pause
exit /b 0

:startup_failed
echo [FAIL] UAT launcher exited with code %UAT_EXIT%. Read the errors above.
echo If services are already running, use their URLs; do not start a second stack.
call :addresses
echo Status: "%GIT_BASH%" --noprofile --norc "%UAT_SCRIPT%" status
echo Stop:   "%GIT_BASH%" --noprofile --norc "%UAT_SCRIPT%" stop
pause
exit /b %UAT_EXIT%

:bash_missing
echo [FAIL] Git for Windows Bash was not found in the standard installation paths.
echo Install Git for Windows or correct the GIT_BASH path in this BAT.
pause
exit /b 1

:portable
echo Starting foreground UAT. Generation paused. Press Ctrl+C to stop.
python scripts\start_local_uat.py
set "UAT_EXIT=%ERRORLEVEL%"
pause
exit /b %UAT_EXIT%

:root_failed
echo [FAIL] Cannot enter the project directory containing this BAT.
pause
exit /b 1

:addresses
echo Frontend:   http://127.0.0.1:5173/
echo Admin:      http://127.0.0.1:5174/engines
echo Backend:    http://127.0.0.1:8000/docs
echo Health:     http://127.0.0.1:8000/api/health
echo Controller: http://127.0.0.1:9100/health
exit /b 0
