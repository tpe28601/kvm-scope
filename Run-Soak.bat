@echo off
setlocal
rem Real-hardware loopback soak. Usage: Run-Soak.bat --com COM10 --minutes 5
call "%~dp0find-python.bat"
if defined TB_ACTIVE_TOOL (
  call "%TB_ACTIVE_TOOL%\Run-Soak.bat" %*
  exit /b
)
if not defined TB_PYTHON (
  echo Compatible Python 3.11+ was not found. Download the package with Python included or install Python 3.11+. 1>&2
  exit /b 5
)
"%TB_PYTHON%" "%~dp0tools\soak_loopback.py" %*
exit /b %ERRORLEVEL%
