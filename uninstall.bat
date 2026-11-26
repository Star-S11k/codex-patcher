@echo off
setlocal
net session >nul 2>&1
if %errorlevel% neq 0 (
  echo [!] requesting administrator rights...
  powershell -NoProfile -Command "Start-Process -Verb RunAs -FilePath '%~f0' -ArgumentList '%*'"
  exit /b
)
set PY=python
where py >nul 2>&1 && set PY=py -3
%PY% "%~dp0codex_ru_patcher.py" uninstall %*
echo.
pause
