@echo off
cd /d "%~dp0programme" || goto pas_installe
if not exist ".venv\Scripts\pythonw.exe" goto pas_installe
start "" ".venv\Scripts\pythonw.exe" application.py
exit /b

:pas_installe
echo Le logiciel n'est pas encore installe.
echo Double-cliquez d'abord sur "1 - Installer".
echo.
pause
