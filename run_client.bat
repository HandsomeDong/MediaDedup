@echo off
setlocal
cd /d "%~dp0"
if not defined MEDIADEDUP_CLIENT_CONFIG set "MEDIADEDUP_CLIENT_CONFIG=%~dp0client.toml"
call "%~dp0scripts\select_python.bat"
if errorlevel 1 goto :failed
set "PYTHONPATH=%~dp0src"
echo Using Python: "%MEDIADEDUP_PYTHON_EXE%"
"%MEDIADEDUP_PYTHON_EXE%" -m mediadedup.windows_client %*
if errorlevel 1 goto :failed
exit /b 0

:failed
echo.
pause
exit /b 1
