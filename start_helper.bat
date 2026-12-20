@echo off
setlocal
cd /d "%~dp0"
title Warehouse Ops Studio - helper

echo Starting server in a new window...
start "Warehouse Ops server" cmd /k run_server.bat

echo Waiting for http://localhost:8000/health ...
set /a tries=0
:wait
set /a tries+=1
if %tries% GTR 90 goto timeout
curl -s -o nul http://localhost:8000/health && goto up
timeout /t 2 /nobreak >nul
goto wait

:up
echo Server is up - opening the UI.
start "" http://localhost:8000
exit /b 0

:timeout
echo Server did not respond in time. Check the server window for errors.
pause
