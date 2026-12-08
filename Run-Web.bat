@echo off
setlocal
rem Interpreter search per Dev-Toolbox TOOL-SPEC: DEVTOOLBOX_PYTHON > .venv > py > python
set "TOOL=%~dp0"
set "PY="
if defined DEVTOOLBOX_PYTHON set "PY=%DEVTOOLBOX_PYTHON%"
if not defined PY if exist "%TOOL%.venv\Scripts\python.exe" set "PY=%TOOL%.venv\Scripts\python.exe"
if not defined PY (where py >nul 2>nul && set "PY=py -3")
if not defined PY (where python >nul 2>nul && set "PY=python")
if not defined PY (echo Python 3.10+ not found. Install Python or set DEVTOOLBOX_PYTHON. & pause & exit /b 5)
%PY% "%TOOL%bios_automation\web.py" --open-browser %*
exit /b %ERRORLEVEL%
