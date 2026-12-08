@echo off
setlocal
rem MCP stdio server (auto-starts the Core Service daemon headless when needed).
set "TOOL=%~dp0"
set "PY="
if defined DEVTOOLBOX_PYTHON set "PY=%DEVTOOLBOX_PYTHON%"
if not defined PY if exist "%TOOL%.venv\Scripts\python.exe" set "PY=%TOOL%.venv\Scripts\python.exe"
if not defined PY (where py >nul 2>nul && set "PY=py -3")
if not defined PY (where python >nul 2>nul && set "PY=python")
if not defined PY (echo Python 3.10+ not found. Install Python or set DEVTOOLBOX_PYTHON. 1>&2 & exit /b 5)
"%PY%" "%TOOL%mcp_server.py" %*
exit /b %ERRORLEVEL%
