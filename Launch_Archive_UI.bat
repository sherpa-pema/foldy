@echo off
setlocal enabledelayedexpansion
title Chungba Wildlife Archive Studio

cd /d "%~dp0"

echo ============================================================
echo   Chungba Wildlife Archive Organizer - Local Studio
echo ============================================================
echo.

set "PYTHON_EXE="
if exist ".venv\Scripts\python.exe" (
    set "PYTHON_EXE=.venv\Scripts\python.exe"
) else if exist "..\.venv\Scripts\python.exe" (
    set "PYTHON_EXE=..\.venv\Scripts\python.exe"
) else (
    set "PYTHON_EXE=python"
)

if exist "C:\tools\llama.cpp\llama-server.exe" (
    set "PATH=C:\tools\llama.cpp;!PATH!"
) else if exist "%USERPROFILE%\AppData\Local\Programs\llama.cpp\llama-server.exe" (
    set "PATH=%USERPROFILE%\AppData\Local\Programs\llama.cpp;!PATH!"
)

set "PORT=8848"
set "URL=http://127.0.0.1:%PORT%"

echo Starting Studio Server on %URL%...
echo (All media operations are strictly non-destructive and read-only)
echo.

start "" /B "%PYTHON_EXE%" -m archive_org.cli ui --host 127.0.0.1 --port %PORT% --no-browser

echo Waiting for Studio UI to initialize...
:wait_loop
powershell -Command "try { $r = Invoke-WebRequest -Uri '%URL%/api/system/health' -UseBasicParsing -TimeoutSec 1; if ($r.StatusCode -eq 200) { exit 0 } else { exit 1 } } catch { exit 1 }" >nul 2>&1
if %ERRORLEVEL% equ 0 goto ready
timeout /t 1 /nobreak >nul
goto wait_loop

:ready
echo.
echo ============================================================
echo   Chungba Archive Studio is running at %URL%
echo   Keep this window minimized while using the app,
echo   or close this window / press Ctrl+C to stop safely.
echo ============================================================
echo.

start "" "%URL%"

pause
