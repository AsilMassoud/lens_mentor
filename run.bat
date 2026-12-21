@echo off
rem Starts Lens Mentor and opens it in the browser. Usage: .\run   or   .\run 8001
set PORT=%1
if "%PORT%"=="" set PORT=8000
cd /d "%~dp0lens_app"
start "" /b cmd /c "ping -n 4 127.0.0.1 >nul & start http://127.0.0.1:%PORT%/"
..\venv\Scripts\python.exe manage.py runserver %PORT%
