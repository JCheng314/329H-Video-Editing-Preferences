@echo off
setlocal
title Study launcher
cd /d "%~dp0" || goto failed

set "study_python=python"
if exist "%USERPROFILE%\anaconda3\python.exe" set "study_python=%USERPROFILE%\anaconda3\python.exe"

"%study_python%" -c "import json, urllib.request; client = urllib.request.build_opener(urllib.request.ProxyHandler({})); response = client.open('http://127.0.0.1:8329/api/state', timeout=2); raise SystemExit(0 if 'stage' in json.load(response) else 1)" >nul 2>&1
if not errorlevel 1 (
    start "" "http://127.0.0.1:8329/"
    exit /b 0
)

echo Keep this window open while you use the study.
"%study_python%" "%~dp0label_app.py" serve --open-browser
if not errorlevel 1 exit /b 0

:failed
echo.
echo The study could not start. See the error above before closing this window.
pause
exit /b 1
