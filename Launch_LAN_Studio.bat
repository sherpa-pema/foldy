@echo off
setlocal enabledelayedexpansion
title Chungba Wildlife Archive Studio (LAN Server)

cd /d "%~dp0"

echo ============================================================
echo   Chungba Wildlife Archive Organizer - Local LAN Studio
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

for /f "tokens=*" %%i in ('powershell -NoProfile -Command "(Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.InterfaceAlias -notlike '*Loopback*' -and $_.IPAddress -notlike '169.254*' } | Select-Object -First 1).IPAddress"') do set "LAN_IP=%%i"

if "%LAN_IP%"=="" set "LAN_IP=127.0.0.1"

echo Detected Local LAN IP: %LAN_IP%
echo Starting Studio Server accessible to your phone and local devices...
echo Phone Access URL: http://%LAN_IP%:%PORT%
echo PC Local Access URL: http://127.0.0.1:%PORT%
echo.

start "" /B "%PYTHON_EXE%" -m archive_org.cli ui --host 0.0.0.0 --port %PORT% --no-browser

echo Waiting for Studio UI to initialize...
:wait_loop
powershell -NoProfile -Command "try { $r = Invoke-WebRequest -Uri 'http://127.0.0.1:%PORT%/api/system/health' -UseBasicParsing -TimeoutSec 1; if ($r.StatusCode -eq 200) { exit 0 } else { exit 1 } } catch { exit 1 }" >nul 2>&1
if %ERRORLEVEL% equ 0 goto ready
timeout /t 1 /nobreak >nul
goto wait_loop

:ready
echo.
echo ============================================================
echo   Chungba Archive Studio is LIVE on your local network!
echo   Open this URL on your phone's browser:
echo   --^> http://%LAN_IP%:%PORT%
echo ============================================================
echo.

start "" "http://127.0.0.1:%PORT%"

pause
