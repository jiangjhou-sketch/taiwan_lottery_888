@echo off
cd /d "%~dp0"
where python >nul 2>nul && (python server.py & exit /b)
where py >nul 2>nul && (py -3 server.py & exit /b)
echo Python 3 was not found.
echo Install it from https://www.python.org/downloads/ (tick "Add Python to PATH"), then double-click this file again.
pause
