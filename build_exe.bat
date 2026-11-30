@echo off
REM Builds the Windows programs from flex_discovery.py:
REM   dist\FlexDiscovery.exe        - graphical user interface
REM   dist\flex_discovery_cli.exe   - console version
REM Requirement: Python 3.9+ for Windows (python.org, tick "Add to PATH")
REM Put this file in the same folder as flex_discovery.py and double-click it.

cd /d "%~dp0"
python -m pip install --upgrade pyinstaller PySide6
if errorlevel 1 goto error

python -m PyInstaller --noconfirm --onefile --windowed --name FlexDiscovery flex_discovery.py
if errorlevel 1 goto error

python -m PyInstaller --noconfirm --onefile --console --exclude-module PySide6 --name flex_discovery_cli flex_discovery.py
if errorlevel 1 goto error

echo.
echo Done:
echo   %~dp0dist\FlexDiscovery.exe
echo   %~dp0dist\flex_discovery_cli.exe
echo flex_discovery.ini is created next to the .exe on first start.
pause
exit /b 0

:error
echo.
echo Build failed. Is Python installed and in PATH?
pause
exit /b 1
