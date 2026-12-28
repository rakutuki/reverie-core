@echo off
setlocal EnableExtensions
chcp 65001 >nul 2>&1

cd /d "%~dp0"

set "VENV_PY=.venv\Scripts\python.exe"
set "PORT=18090"
set "OPEN_BROWSER=1"

:parse_args
if "%~1"=="" goto args_done
if /I "%~1"=="--no-browser" (
    set "OPEN_BROWSER=0"
    shift
    goto parse_args
)
if /I "%~1"=="--port" (
    if not "%~2"=="" (
        set "PORT=%~2"
        shift
        shift
        goto parse_args
    )
    echo [ERROR] --port requires a numeric value.
    exit /b 1
)
echo [WARN] Ignoring unknown flag: %~1
shift
goto parse_args
:args_done

if not exist "%VENV_PY%" (
    echo [ERROR] %VENV_PY% was not found.
    echo         Please run SETUP-REVERIE.bat first.
    exit /b 1
)

for /f "delims=0123456789" %%i in ("%PORT%") do (
    echo [ERROR] --port must be numeric, got: %PORT%
    exit /b 1
)
if "%PORT%"=="8080" (
    echo [ERROR] Port 8080 is reserved for upstream LLM and cannot be bound locally.
    exit /b 1
)

echo ========================================================
echo  reverie-core Standalone Demo Preview (port %PORT%)
echo  Works offline even when engram-kernel-ai :18080 is off
echo ========================================================
echo [INFO] Avatar Stage: http://127.0.0.1:%PORT%/avatar
echo [INFO] HUD Panel:    http://127.0.0.1:%PORT%/hud

start "" /B "%VENV_PY%" -m reverie.cli demo-speech --url "http://127.0.0.1:%PORT%" --wait-ready-sec 15 >nul 2>&1

if "%OPEN_BROWSER%"=="1" (
    "%VENV_PY%" -m reverie.cli serve --port %PORT% --open-avatar
) else (
    "%VENV_PY%" -m reverie.cli serve --port %PORT%
)
exit /b %ERRORLEVEL%
