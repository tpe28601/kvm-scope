@echo off
setlocal
rem Web UI. Python: bundled runtime > shared Python > DEVTOOLBOX_PYTHON > .venv > py/python (3.11+).
call "%~dp0find-python.bat"
if defined TB_ACTIVE_TOOL (
  call "%TB_ACTIVE_TOOL%\Run-Web.bat" %*
  exit /b
)
if not defined TB_PYTHON (
  echo Compatible Python 3.11+ was not found. Download the package with Python included or install Python 3.11+.
  pause
  exit /b 5
)
"%TB_PYTHON%" "%~dp0bios_automation\web.py" --open-browser %*
exit /b %ERRORLEVEL%
