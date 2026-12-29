@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
title UnknownPlayer
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "APP_ENV=%LOCALAPPDATA%\UnknownPlayer\venv"
set "APP_PY=%APP_ENV%\Scripts\python.exe"
if not exist "%APP_PY%" (
  where uv >nul 2>&1
  if not errorlevel 1 (
    uv venv --python 3.10 "%APP_ENV%" || goto failed
  ) else (
    python -m venv "%APP_ENV%" || goto failed
  )
)
"%APP_PY%" -c "import unknownplayer.api, unknownplayer.launcher, psutil" 2>nul
if errorlevel 1 (
  where uv >nul 2>&1
  if not errorlevel 1 (
    uv pip install --python "%APP_PY%" -r requirements.txt || goto failed
  ) else (
    "%APP_PY%" -m pip install -r requirements.txt || goto failed
  )
)
if not exist "dist\index.html" (
  call npm.cmd ci --no-fund --no-audit || goto failed
  call npm.cmd run build || goto failed
)
"%APP_PY%" -m unknownplayer --open --restart-idle
if errorlevel 1 goto failed
exit /b 0
:failed
echo UnknownPlayer could not start. See the error above and README.md.
pause
exit /b 1
