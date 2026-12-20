@echo off
rem Run the panel in a console window. Paths are relative to this file, so the folder can
rem live anywhere -- an absolute path here worked only on the machine it was written on.
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
	echo .venv not found. Create it first:
	echo     python -m venv .venv
	echo     .venv\Scripts\python.exe -m pip install -r requirements\browser.txt
	pause
	exit /b 1
)

rem No built-in authentication. Keep the panel on loopback by default.
if not defined PANEL_HOST set PANEL_HOST=127.0.0.1

".venv\Scripts\python.exe" run.py
