@echo off
setlocal
rem MCP stdio server (auto-starts the Core Service daemon headless when needed).
call "%~dp0find-python.bat"
if defined TB_ACTIVE_TOOL (
  call "%TB_ACTIVE_TOOL%\Run-MCP.bat" %*
  exit /b
)
if not defined TB_PYTHON (
  echo Compatible Python 3.11+ was not found. Download the package with Python included or install Python 3.11+. 1>&2
  exit /b 5
)
"%TB_PYTHON%" "%~dp0mcp_server.py" %*
exit /b %ERRORLEVEL%
