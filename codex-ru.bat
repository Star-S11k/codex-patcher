@echo off
setlocal
set PY=python
where py >nul 2>&1 && set PY=py -3
%PY% "%~dp0codex_ru_patcher.py" %*
