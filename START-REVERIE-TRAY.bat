@echo off
setlocal enabledelayedexpansion

set "REPO_DIR=%~dp0"
if "%REPO_DIR:~-1%"=="\" set "REPO_DIR=%REPO_DIR:~0,-1%"
cd /d "%REPO_DIR%"

set "CONSOLE_MODE=0"
set "REST="

:parse
if "%~1"=="" goto parsed
if /I "%~1"=="--console" goto parse_console
set REST=!REST! "%~1"
shift
goto parse
:parse_console
set "CONSOLE_MODE=1"
shift
goto parse

:parsed
if "%CONSOLE_MODE%"=="1" (
    if not exist "%REPO_DIR%\.venv\Scripts\python.exe" (
        echo [reverie] .venv\Scripts\python.exe not found. Run: uv venv ^&^& uv pip install -e .
        exit /b 1
    )
    "%REPO_DIR%\.venv\Scripts\python.exe" -m reverie.cli tray !REST!
    exit /b !ERRORLEVEL!
)

if not exist "%REPO_DIR%\.venv\Scripts\pythonw.exe" (
    echo [reverie] .venv\Scripts\pythonw.exe not found. Run: uv venv ^&^& uv pip install -e .
    exit /b 1
)
start "" /B "%REPO_DIR%\.venv\Scripts\pythonw.exe" -m reverie.cli tray --open-avatar !REST!
endlocal
exit /b 0
