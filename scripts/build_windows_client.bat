@echo off
setlocal
cd /d "%~dp0\.."
call "%~dp0select_python.bat"
if errorlevel 1 exit /b 1

set "PYTHONPATH=%CD%\src"
set "CLIENT_PYTHON=build\windows-venv\Scripts\python.exe"
if not exist "%CLIENT_PYTHON%" "%MEDIADEDUP_PYTHON_EXE%" -m venv build\windows-venv
if errorlevel 1 exit /b 1
"%CLIENT_PYTHON%" -m pip install --disable-pip-version-check -r scripts\windows-client-requirements.txt
if errorlevel 1 exit /b 1

rem Always build in staging, never replace an unpacked client or its client.toml.
rem Anaconda keeps Tcl/Tk and SSL DLLs outside the virtual environment.
setlocal
for /f "delims=" %%D in ('%CLIENT_PYTHON% -c "import sys; print(sys.base_prefix)"') do if exist "%%D\Library\bin" set "PATH=%%D\Library\bin;%PATH%"
"%CLIENT_PYTHON%" -m PyInstaller --noconfirm --clean --windowed --noupx ^
  --name MediaDedupClient --distpath build\windows-staging ^
  --icon "src\mediadedup\web\assets\app-icon.ico" ^
  --paths src --collect-all webview ^
  --add-data "src\mediadedup\web\assets\app-icon.ico;mediadedup\web\assets" ^
  --add-data "src\mediadedup\web\assets\app-icon.png;mediadedup\web\assets" ^
  "src\mediadedup\windows_client.py"
if errorlevel 1 exit /b 1
endlocal

"%CLIENT_PYTHON%" scripts\package_windows_client.py
exit /b %errorlevel%
