@echo off
setlocal
cd /d "%~dp0"

python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name "Codex Patcher" ^
  --collect-submodules codex_ru ^
  --paths "%~dp0.." ^
  --distpath "%~dp0" ^
  --workpath "%TEMP%\codex-patcher-build" ^
  --specpath "%TEMP%\codex-patcher-build" ^
  "%~dp0app.py"

if errorlevel 1 (
  echo Build failed.
  exit /b 1
)

echo.
echo Done: "%~dp0Codex Patcher.exe"
