@echo off
setlocal
cd /d "%~dp0"
if not exist "dist\index.html" (
  echo The bundled frontend dist directory was not found. Extract the entire ZIP.
  goto :error
)
if not exist ".venv\Scripts\python.exe" (
  py -3.12 -m venv .venv
  if errorlevel 1 goto :error
)
if not exist ".venv\FIP-dependencies-v04.ok" (
  echo First run: installing Python dependencies. Internet is required once.
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
  if errorlevel 1 goto :error
  type nul > ".venv\FIP-dependencies-v04.ok"
)
echo FIP Quant is starting. Open http://127.0.0.1:8790/ once the server is ready.
".venv\Scripts\python.exe" -m uvicorn backend.app:app --host 127.0.0.1 --port 8790 --no-proxy-headers
if errorlevel 1 goto :error
exit /b 0
:error
echo Startup failed. Install 64-bit Python 3.12 with the Windows Python Launcher,
echo check Internet access for first setup, and ensure port 8790 is not in use.
pause
exit /b 1
