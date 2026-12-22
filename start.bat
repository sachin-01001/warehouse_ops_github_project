@echo off
title Warehouse Ops and Book Extractor Studio
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo Python nahi mila. python.org se Python 3.10+ install karein ^(Add to PATH tick karein^).
  pause
  exit /b 1
)

if not exist ".venv\Scripts\activate.bat" (
  echo [1/3] Virtual environment bana raha hoon...
  python -m venv .venv
)
call ".venv\Scripts\activate.bat"

if not exist ".venv\.deps_ok" (
  echo [2/3] Packages install ho rahe hain ^(sirf pehli baar^)...
  python -m pip install --upgrade pip
  pip install -r requirements.txt
  if errorlevel 1 ( echo Install fail hua. & pause & exit /b 1 )
  python -m playwright install chromium firefox
  echo ok> ".venv\.deps_ok"
)

echo [3/3] Server start ho raha hai: http://localhost:8000
start "" http://localhost:8000
python -m uvicorn server:app --host 0.0.0.0 --port 8000
pause
