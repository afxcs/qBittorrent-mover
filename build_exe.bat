@echo off
REM Builds QBitManager.exe from qbit_manager.py using PyInstaller.
REM Run this on Windows, from the folder containing qbit_manager.py.

echo Installing dependencies (requests + pyinstaller)...
pip install -r requirements.txt pyinstaller

echo.
echo Building QBitManager.exe ...
pyinstaller --onefile --windowed --name QBitManager qbit_manager.py

echo.
echo Done. Your EXE is at: dist\QBitManager.exe
pause
