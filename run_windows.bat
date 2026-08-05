@echo off
setlocal
cd /d "%~dp0"
call "%~dp0scripts\select_python.bat"
if errorlevel 1 goto :failed
set "PYTHONPATH=%~dp0src"
set "MEDIADEDUP_DATA_DIR=%~dp0data"
"%MEDIADEDUP_PYTHON_EXE%" -m mediadedup
if errorlevel 1 goto :failed
endlocal
exit /b 0

:failed
echo.
pause
endlocal
exit /b 1
