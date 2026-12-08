@echo off
setlocal
rem Real-hardware loopback soak. Usage: Run-Soak.bat --com COM10 --minutes 5
set "TOOL=%~dp0"
set "PY="
if defined DEVTOOLBOX_PYTHON set "PY=%DEVTOOLBOX_PYTHON%"
if not defined PY if exist "%TOOL%.venv\Scripts\python.exe" set "PY=%TOOL%.venv\Scripts\python.exe"
if not defined PY (where py >nul 2>nul && set "PY=py -3")
if not defined PY (where python >nul 2>nul && set "PY=python")
if not defined PY (echo Python 3.10+ not found. Install Python or set DEVTOOLBOX_PYTHON. 1>&2 & exit /b 5)
"%PY%" "%TOOL%tools\soak_loopback.py" %*
exit /b %ERRORLEVEL%
