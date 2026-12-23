@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"

echo [Warehouse Ops v50] Checking Python...
where python >nul 2>nul
if errorlevel 1 (
    echo ERROR: Python not found in PATH.
    pause
    exit /b 1
)

if exist "requirements.txt" (
    echo [Warehouse Ops v50] Checking Python dependencies...
    python -m pip install --disable-pip-version-check -q -r requirements.txt
)

if not exist ".playwright_ready" (
    echo [Warehouse Ops v50] Installing Playwright Chromium once...
    python -m playwright install chromium
    if not errorlevel 1 type nul > ".playwright_ready"
)

python -W error::SyntaxWarning -m py_compile asin_link_scanner.py clean_project.py pack_project.py server.py worker.py 2>nul
if errorlevel 1 (
    echo WARNING: Compile check reported an issue on one of the studio scripts.
)

set "PORT=8000"
if not "%~1"=="" set "PORT=%~1"
echo [Warehouse Ops v50] Starting server at http://localhost:%PORT%/
start "" "http://localhost:%PORT%/"
python -m uvicorn server:app --host 0.0.0.0 --port %PORT%
pause
endlocal
