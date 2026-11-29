@echo off
REM Builds flex_discovery.exe from flex_discovery.py
REM Requirement: Python 3 for Windows (python.org, tick "Add to PATH")
REM Put this file in the same folder as flex_discovery.py and double-click it.

cd /d "%~dp0"
python -m pip install --upgrade pyinstaller
if errorlevel 1 goto error

python -m PyInstaller --onefile --console --name flex_discovery flex_discovery.py
if errorlevel 1 goto error

echo.
echo Done: %~dp0dist\flex_discovery.exe
echo flex_discovery.ini will be created next to the .exe on first start.
pause
exit /b 0

:error
echo.
echo Build failed. Is Python installed and in PATH?
pause
exit /b 1
