@echo off
setlocal
cd /d "%~dp0"
set "PYTHONPATH=%~dp0src"
set "MEDIADEDUP_DATA_DIR=%~dp0data"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -m mediadedup
) else (
  py -3.11 -m mediadedup
)
endlocal
