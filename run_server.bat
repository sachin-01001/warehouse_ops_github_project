@echo off
title Book Extractor Server Launcher (v13)

if /I "%~1" NEQ "--in-cmd" (
    start "Book Extractor Server (v13)" cmd /k call "%~f0" --in-cmd
    exit /b
)

cd /d "%~dp0"
echo ============================================================
echo   Universal Book Extractor Studio - Requirement Check ^& Server
echo ============================================================
echo Folder: %CD%
echo.

set "PY_CMD="
where py >nul 2>nul
if %errorlevel% equ 0 (
    py -3.12 --version >nul 2>nul
    if %errorlevel% equ 0 set "PY_CMD=py -3.12"
)

if not defined PY_CMD (
    where py >nul 2>nul
    if %errorlevel% equ 0 (
        py --version >nul 2>nul
        if %errorlevel% equ 0 set "PY_CMD=py"
    )
)

if not defined PY_CMD (
    where python >nul 2>nul
    if %errorlevel% equ 0 (
        python --version >nul 2>nul
        if %errorlevel% equ 0 set "PY_CMD=python"
    )
)

if not defined PY_CMD (
    echo [ERROR] Python nahi mila! Kripya Python 3.12 install karein.
    pause
    exit /b 1
)

echo [OK] Python command detected: %PY_CMD%
%PY_CMD% --version
echo.

echo [CHECK] Checking required packages (fastapi, uvicorn, playwright, pydantic, pytesseract, Pillow)...
%PY_CMD% -c "import fastapi, uvicorn, playwright, pydantic, pytesseract, PIL" >nul 2>nul
if %errorlevel% neq 0 (
    echo [INFO] Kuch packages missing hain. requirements.txt install kiya ja raha hai...
    %PY_CMD% -m pip install -r requirements.txt
    if %errorlevel% neq 0 (
        echo [ERROR] Requirements install karne mein dikkat aayi!
        pause
        exit /b 1
    )
    echo [OK] Requirements install ho gaye.
) else (
    echo [OK] Sabhi zaroori requirements pehle se installed hain.
)

echo.
echo [START] Starting FastAPI server on http://127.0.0.1:8000 ...
echo [INFO] Server band karne ke liye is CMD window mein Ctrl + C dabayein.
echo ============================================================
echo.

%PY_CMD% server.py
echo.
echo [STOPPED] Server band ho gaya.
pause
