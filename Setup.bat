@echo off
REM Opens the setup window. ASCII only on purpose: .bat is read in the system codepage.
cd /d "%~dp0"
if exist "%USERPROFILE%\.venvs\tray-tools\Scripts\pythonw.exe" (
  start "" "%USERPROFILE%\.venvs\tray-tools\Scripts\pythonw.exe" "%~dp0setup_gui.py"
  exit /b
)
where py >nul 2>nul && (py setup.py & goto :end)
where python >nul 2>nul && (python setup.py & goto :end)
echo Python was not found. Install Python 3.10 or later for your user, then run this again.
:end
if errorlevel 1 pause
