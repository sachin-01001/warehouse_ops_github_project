@echo off
title Amazon.in & Amazon.com Book Extractor Server
python -m pip install -r requirements.txt
python -m playwright install chromium
uvicorn server:app --host 127.0.0.1 --port 8000 --reload
pause
