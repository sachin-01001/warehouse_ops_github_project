@echo off
cd /d "%~dp0"
pip install -r requirements.txt
python -m playwright install chromium
python -m uvicorn server:app --host 0.0.0.0 --port 8000
pause
