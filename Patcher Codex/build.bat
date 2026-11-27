@echo off
setlocal
cd /d "%~dp0"

python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name "Codex Patcher" ^
  --icon "%~dp0patcher.ico" ^
  --add-data "%~dp0patcher.ico:." ^
  --collect-submodules codex_ru ^
  --paths "%~dp0.." ^
  --distpath "." ^
  --workpath "%TEMP%\codex-patcher-build" ^
  --specpath "%TEMP%\codex-patcher-build" ^
  "%~dp0app.py"

if errorlevel 1 (
  echo Build failed.
  exit /b 1
)

echo.
echo Done: "%~dp0Codex Patcher.exe"
