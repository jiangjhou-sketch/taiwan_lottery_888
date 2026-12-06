@echo off
cd /d "%~dp0"
where python >nul 2>nul && (python check_api.py & pause & exit /b)
where py >nul 2>nul && (py -3 check_api.py & pause & exit /b)
echo Python 3 was not found. Install it from https://www.python.org/downloads/
pause
