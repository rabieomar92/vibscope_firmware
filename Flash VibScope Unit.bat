@echo off
rem Opens the VibScope Unit Flasher window.
cd /d "%~dp0"
set PY=python
where py >nul 2>nul
if %errorlevel%==0 set PY=py -3
rem pyserial lists the COM ports and reads the board's current profile.
%PY% -c "import serial" >nul 2>nul
if errorlevel 1 %PY% -m pip install --user --quiet pyserial
%PY% scripts\flash_unit_gui.py
if errorlevel 1 (
  echo.
  echo The flasher could not start. Install Python 3 from python.org and tick
  echo "Add python.exe to PATH", then double-click this file again.
  pause
)
