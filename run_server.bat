@echo off
setlocal
cd /d "%~dp0"
call "%~dp0scripts\select_python.bat"
if errorlevel 1 goto :failed
set "PYTHONPATH=%~dp0src"
"%MEDIADEDUP_PYTHON_EXE%" -c "import fastapi, uvicorn" >nul 2>&1
if errorlevel 1 (
  echo FastAPI dependencies are missing from:
  echo   "%MEDIADEDUP_PYTHON_EXE%"
  echo Install them with:
  echo   "%MEDIADEDUP_PYTHON_EXE%" -m pip install -e "%~dp0"
  goto :failed
)
echo Using Python: "%MEDIADEDUP_PYTHON_EXE%"
"%MEDIADEDUP_PYTHON_EXE%" -m mediadedup.api.server %*
if errorlevel 1 goto :failed
exit /b 0

:failed
echo.
pause
exit /b 1
