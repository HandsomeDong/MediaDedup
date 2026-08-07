@echo off
setlocal
cd /d "%~dp0\.."
call "%~dp0select_python.bat"
if errorlevel 1 exit /b 1

"%MEDIADEDUP_PYTHON_EXE%" -m pip install -e ".[dev,windows-client]"
if errorlevel 1 exit /b 1

"%MEDIADEDUP_PYTHON_EXE%" -m PyInstaller --noconfirm --clean --windowed ^
  --name MediaDedupClient ^
  --icon "src\mediadedup\web\assets\app-icon.ico" ^
  --paths src ^
  --collect-all webview ^
  --add-data "src\mediadedup\web\assets;mediadedup\web\assets" ^
  "src\mediadedup\windows_client.py"
if errorlevel 1 exit /b 1

echo MediaDedupClient.exe has been created under dist\MediaDedupClient\
exit /b 0
