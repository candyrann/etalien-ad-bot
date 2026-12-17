@echo off
chcp 65001 >nul
setlocal
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] python not found in PATH.
  pause
  exit /b 1
)

if "%~1"=="" (
  python "%~dp0abot\bot.py"
) else (
  python "%~dp0abot\bot.py" %*
)

echo.
echo Done. Exit code: %errorlevel%
pause
