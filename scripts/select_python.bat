@echo off
rem Select one Python interpreter for every MediaDedup launcher.
rem Priority: explicit override, project virtual environment, registered Python 3.11,
rem known Anaconda installation, then PATH (only when it is new enough).

if defined MEDIADEDUP_PYTHON if exist "%MEDIADEDUP_PYTHON%" set "MEDIADEDUP_PYTHON_EXE=%MEDIADEDUP_PYTHON%"
if not defined MEDIADEDUP_PYTHON_EXE if exist "%~dp0..\.venv\Scripts\python.exe" set "MEDIADEDUP_PYTHON_EXE=%~dp0..\.venv\Scripts\python.exe"
if not defined MEDIADEDUP_PYTHON_EXE for /f "delims=" %%P in ('py -3.11 -c "import sys; print(sys.executable)" 2^>nul') do set "MEDIADEDUP_PYTHON_EXE=%%P"
if not defined MEDIADEDUP_PYTHON_EXE if exist "C:\ProgramData\anaconda3\python.exe" set "MEDIADEDUP_PYTHON_EXE=C:\ProgramData\anaconda3\python.exe"
if not defined MEDIADEDUP_PYTHON_EXE for /f "delims=" %%P in ('python -c "import sys; print(sys.executable if sys.version_info ^>= (3,11) else '')" 2^>nul') do if not "%%P"=="" set "MEDIADEDUP_PYTHON_EXE=%%P"

if not defined MEDIADEDUP_PYTHON_EXE (
  echo MediaDedup requires Python 3.11 or newer, but no suitable interpreter was found.
  echo Install Python 3.11+ or create .venv in the project directory.
  exit /b 1
)

"%MEDIADEDUP_PYTHON_EXE%" -c "import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)" >nul 2>&1
if errorlevel 1 (
  echo The selected Python is older than 3.11: "%MEDIADEDUP_PYTHON_EXE%"
  set "MEDIADEDUP_PYTHON_EXE="
  exit /b 1
)
exit /b 0
