@echo off
title Warehouse Ops & Book Extractor Studio Helper v23 (localhost:8000)
echo Installing / checking dependencies...
pip install -r requirements.txt
echo Starting Real-Browser Extraction & USPS Tracking Server on http://localhost:8000 ...
python server.py
pause
