@echo off
setlocal
rem Headless Core Service daemon (no browser). Same interpreter search as Run-Web.bat.
call "%~dp0find-python.bat"
if defined TB_ACTIVE_TOOL (
  call "%TB_ACTIVE_TOOL%\Run-Service.bat" %*
  exit /b
)
if not defined TB_PYTHON (
  echo Compatible Python 3.11+ was not found. Download the package with Python included or install Python 3.11+.
  pause
  exit /b 5
)
"%TB_PYTHON%" "%~dp0bios_automation\web.py" %*
exit /b %ERRORLEVEL%
