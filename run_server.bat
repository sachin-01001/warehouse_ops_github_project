@echo off
setlocal
cd /d "%~dp0"
title Warehouse Ops Studio - server

if not exist ".venv\Scripts\activate.bat" (
  echo Creating virtual environment...
  py -3 -m venv .venv 2>nul || python -m venv .venv
)
call ".venv\Scripts\activate.bat"

echo Installing / checking dependencies...
python -m pip install -q --upgrade pip
pip install -q -r requirements.txt

if not exist ".playwright_ok" (
  echo Installing Playwright browsers ^(one time^)...
  python -m playwright install chromium firefox && echo ok> .playwright_ok
)

echo.
echo  Server:  http://localhost:8000
echo  Health:  http://localhost:8000/health
echo.
python -m uvicorn server:app --host 127.0.0.1 --port 8000
pause
