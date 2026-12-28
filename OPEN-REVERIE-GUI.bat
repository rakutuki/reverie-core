@echo off
setlocal

set "REPO_DIR=%~dp0"
if "%REPO_DIR:~-1%"=="\" set "REPO_DIR=%REPO_DIR:~0,-1%"
cd /d "%REPO_DIR%"

set "PYW_EXE=%REPO_DIR%\.venv\Scripts\pythonw.exe"
if not exist "%PYW_EXE%" (
    echo [reverie] .venv\Scripts\pythonw.exe not found. Run SETUP-REVERIE.bat first.
    exit /b 1
)

start "" "%PYW_EXE%" -m reverie.gui --ensure-tray %*
endlocal
exit /b 0
