@echo off
setlocal
rem CLI. Same interpreter search as Run-Web.bat.
call "%~dp0find-python.bat"
if defined TB_ACTIVE_TOOL (
  call "%TB_ACTIVE_TOOL%\Run-CLI.bat" %*
  exit /b
)
if not defined TB_PYTHON (
  echo Compatible Python 3.11+ was not found. Download the package with Python included or install Python 3.11+.
  exit /b 5
)
"%TB_PYTHON%" "%~dp0bios_automation\cli.py" %*
exit /b %ERRORLEVEL%
