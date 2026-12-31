@echo off
setlocal EnableExtensions
chcp 65001 >nul 2>&1

cd /d "%~dp0"

set "VERIFY_ONLY=0"
set "NON_INTERACTIVE=0"
set "EXIT_CODE=0"
set "VENV_PY=.venv\Scripts\python.exe"
set "BASE_PY="
set "BASE_PY_ARGS="

:parse_args
if "%~1"=="" goto args_done
if /I "%~1"=="--verify-only" (
    set "VERIFY_ONLY=1"
) else if /I "%~1"=="--non-interactive" (
    set "NON_INTERACTIVE=1"
) else (
    echo [WARN] Ignoring unknown flag: %~1
)
shift
goto parse_args
:args_done

echo ========================================================
echo  reverie-core v0.12.0 Setup / Verification
echo ========================================================

if "%VERIFY_ONLY%"=="1" goto do_verify

call :find_python
if not defined BASE_PY (
    echo [ERROR] Python 3.11-3.13 was not found.
    echo         Please install Python 3.11, 3.12, or 3.13 and re-run SETUP-REVERIE.bat.
    set "EXIT_CODE=1"
    goto finish
)

echo [INFO] Found Python: %BASE_PY% %BASE_PY_ARGS%

if exist "%VENV_PY%" (
    echo [INFO] Reusing existing virtual environment at .venv ^(non-destructive^).
) else (
    where uv >nul 2>&1
    if errorlevel 1 (
        echo [INFO] Creating .venv with %BASE_PY% %BASE_PY_ARGS% -m venv .venv ...
        "%BASE_PY%" %BASE_PY_ARGS% -m venv .venv
    ) else (
        echo [INFO] Creating .venv with uv venv .venv ...
        uv venv .venv
    )
    if errorlevel 1 (
        echo [ERROR] Failed to create .venv.
        set "EXIT_CODE=1"
        goto finish
    )
)

if not exist "%VENV_PY%" (
    echo [ERROR] %VENV_PY% is missing after venv setup.
    set "EXIT_CODE=1"
    goto finish
)

where uv >nul 2>&1
if errorlevel 1 (
    echo [INFO] Ensuring psutil^>=6.0 is installed via pip ...
    "%VENV_PY%" -m pip install --upgrade "psutil>=6.0"
    if errorlevel 1 (
        echo [ERROR] Failed to install psutil^>=6.0.
        set "EXIT_CODE=1"
        goto finish
    )
    echo [INFO] Installing reverie-core in editable mode ^(--no-deps^) ...
    "%VENV_PY%" -m pip install -e . --no-deps
    if errorlevel 1 (
        echo [ERROR] Failed to install reverie-core editable package.
        set "EXIT_CODE=1"
        goto finish
    )
) else (
    echo [INFO] Ensuring psutil^>=6.0 is installed via uv pip ...
    uv pip install --python "%VENV_PY%" "psutil>=6.0"
    if errorlevel 1 (
        echo [ERROR] Failed to install psutil^>=6.0.
        set "EXIT_CODE=1"
        goto finish
    )
    echo [INFO] Installing reverie-core in editable mode ^(--no-deps^) ...
    uv pip install --python "%VENV_PY%" -e . --no-deps
    if errorlevel 1 (
        echo [ERROR] Failed to install reverie-core editable package.
        set "EXIT_CODE=1"
        goto finish
    )
)

if not exist "runtime" mkdir "runtime"
if not exist "runtime\managed_mods" mkdir "runtime\managed_mods"

if not exist "runtime\avatar.example.json" (
    echo [INFO] Creating runtime\avatar.example.json ...
    "%VENV_PY%" -c "import json, pathlib; p = pathlib.Path('runtime/avatar.example.json'); p.write_text(json.dumps({'outfit': 'maid', 'obs_chroma_bg': 'dark', 'headdress': True, 'render_mode': 'auto'}, indent=2) + '\n', encoding='utf-8')"
) else (
    echo [INFO] Keeping existing runtime\avatar.example.json.
)

if exist "runtime\avatar.local.json" (
    echo [INFO] Preserving existing runtime\avatar.local.json ^(untouched^).
)

if not exist "runtime\self_study.example.json" (
    echo [INFO] Creating runtime\self_study.example.json ...
    "%VENV_PY%" -c "import json, pathlib; p = pathlib.Path('runtime/self_study.example.json'); p.write_text(json.dumps({'enabled': False, 'study_roots': [], 'remote_ssh_roots': [], 'disk_min_free_gb': 100.0, 'disk_consolidate_free_gb': 115.0, 'vault_budget_mb': 2048.0, 'enforce_c_drive_floor': True, 'auto_study_on_idle': True, 'max_file_kb': 512, 'max_files_per_tick': 12}, indent=2) + '\n', encoding='utf-8')"
) else (
    echo [INFO] Keeping existing runtime\self_study.example.json.
)

if exist "runtime\self_study.local.json" (
    echo [INFO] Preserving existing runtime\self_study.local.json ^(untouched^).
)

if not exist "runtime\multi_pc_mesh.example.json" (
    echo [INFO] Creating runtime\multi_pc_mesh.example.json ...
    "%VENV_PY%" -c "import json, pathlib; p = pathlib.Path('runtime/multi_pc_mesh.example.json'); p.write_text(json.dumps({'enabled': True, 'pc_monitor_url': 'http://127.0.0.1:8090', 'poll_interval_sec': 15.0, 'defer_ssh_when_remote_busy': True, 'remote_busy_gpu_pct': 75.0, 'remote_busy_cpu_pct': 85.0, 'allow_authenticated_lan_satellite': False, 'satellite_shared_token': ''}, indent=2) + '\n', encoding='utf-8')"
) else (
    echo [INFO] Keeping existing runtime\multi_pc_mesh.example.json.
)

if exist "runtime\multi_pc_mesh.local.json" (
    echo [INFO] Preserving existing runtime\multi_pc_mesh.local.json ^(untouched^).
)

echo.
echo [INFO] Verifying installed environment ...
"%VENV_PY%" -c "import psutil, reverie; print('[OK] psutil', psutil.__version__, 'reverie', reverie.__version__)"
if errorlevel 1 (
    echo [ERROR] Verification failed: unable to import psutil or reverie.
    set "EXIT_CODE=1"
    goto finish
)

call :probe_engram
echo.
echo [DONE] Setup completed successfully.
echo Next steps:
echo   - Preview standalone 50Hz lip-sync demo: PREVIEW-REVERIE-DEMO.bat
echo   - Start resident system tray + GUI:      START-REVERIE-TRAY.bat
echo   - Open Native Partner GUI anytime:       OPEN-REVERIE-GUI.bat
goto finish

:do_verify
if not exist "%VENV_PY%" (
    echo [FAIL] %VENV_PY% not found.
    echo        Run SETUP-REVERIE.bat to create the virtual environment.
    set "EXIT_CODE=1"
    goto finish
)
echo [OK] Found %VENV_PY%
"%VENV_PY%" -c "import psutil, reverie; print('[OK] psutil', psutil.__version__, 'reverie', reverie.__version__)"
if errorlevel 1 (
    echo [FAIL] Import check failed for psutil / reverie.
    echo        Run SETUP-REVERIE.bat to repair dependencies.
    set "EXIT_CODE=1"
    goto finish
)
call :probe_engram
echo.
echo [OK] Verify-only check passed.
echo Next steps:
echo   - Preview standalone 50Hz lip-sync demo: PREVIEW-REVERIE-DEMO.bat
echo   - Start resident system tray + GUI:      START-REVERIE-TRAY.bat
echo   - Open Native Partner GUI anytime:       OPEN-REVERIE-GUI.bat
set "EXIT_CODE=0"
goto finish

:probe_engram
"%VENV_PY%" -c "import urllib.request; r = urllib.request.urlopen('http://127.0.0.1:18080/health', timeout=1.5); print('[OK] engram-kernel-ai :18080 is ONLINE (HTTP ' + str(r.status) + ')')" 2>nul
if errorlevel 1 (
    echo [INFO] engram-kernel-ai :18080 is OFFLINE ^(non-fatal; standalone preview mode works offline^).
)
goto :eof

:find_python
if exist "%VENV_PY%" (
    "%VENV_PY%" -c "import sys; raise SystemExit(0 if (3,11) <= sys.version_info[:2] <= (3,13) else 1)" >nul 2>&1
    if not errorlevel 1 (
        set "BASE_PY=%VENV_PY%"
        set "BASE_PY_ARGS="
        goto :eof
    )
)
py -3.13 -c "import sys; raise SystemExit(0 if sys.version_info[:2]==(3,13) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "BASE_PY=py"
    set "BASE_PY_ARGS=-3.13"
    goto :eof
)
py -3.12 -c "import sys; raise SystemExit(0 if sys.version_info[:2]==(3,12) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "BASE_PY=py"
    set "BASE_PY_ARGS=-3.12"
    goto :eof
)
py -3.11 -c "import sys; raise SystemExit(0 if sys.version_info[:2]==(3,11) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "BASE_PY=py"
    set "BASE_PY_ARGS=-3.11"
    goto :eof
)
py -3 -c "import sys; raise SystemExit(0 if (3,11) <= sys.version_info[:2] <= (3,13) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "BASE_PY=py"
    set "BASE_PY_ARGS=-3"
    goto :eof
)
python -c "import sys; raise SystemExit(0 if (3,11) <= sys.version_info[:2] <= (3,13) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "BASE_PY=python"
    set "BASE_PY_ARGS="
    goto :eof
)
goto :eof

:finish
if "%VERIFY_ONLY%"=="0" if "%NON_INTERACTIVE%"=="0" (
    echo.
    pause
)
exit /b %EXIT_CODE%
