@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [reverie-core] .venv not found. Run: uv venv .venv ^&^& uv pip install -e .
    exit /b 1
)

echo [reverie-core] Checking engram-kernel-ai v0.5.0 on http://127.0.0.1:18080/health ...
.venv\Scripts\python.exe -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:18080/health', timeout=1.5); print('[reverie-core] :18080 online!')" 2>nul
if errorlevel 1 (
    echo [reverie-core] Notice: :18080 is not running yet. Starting in graceful degraded mode until engram-kernel-ai starts.
)

echo [reverie-core] Starting Ambient Companion Daemon on http://127.0.0.1:18090 ...
.venv\Scripts\python.exe -m reverie.cli serve --open-hud %*
endlocal
