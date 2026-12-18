@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONNOUSERSITE=1"
set "PATH=%~dp0..\runtime\cpython\Library\bin;%PATH%"
where codex.exe >nul 2>nul
if errorlevel 1 (
  for /f "usebackq delims=" %%I in (`powershell.exe -NoProfile -Command "(Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1).InstallLocation"`) do set "PATH=%%I\app\resources;%PATH%"
)
if not defined STICKER_PYTHON set "STICKER_PYTHON=%~dp0..\runtime\.venv\Scripts\python.exe"
"%STICKER_PYTHON%" -u "%~dp0pipeline.py" %*
set "result=%errorlevel%"
if "%~1"=="" pause
exit /b %result%
