@echo off
setlocal
pushd "%~dp0" || exit /b 1
where uv >nul 2>nul || goto :deps
where node >nul 2>nul || goto :deps
if not exist "frontend\node_modules\vite\bin\vite.js" goto :deps
rem The pinned PyMuPDF wheel targets win_amd64. Use a separate x64
rem environment under Windows 11 ARM emulation unless explicitly configured.
set "SCHOLIUM_ARCH=%PROCESSOR_ARCHITECTURE%"
if defined PROCESSOR_ARCHITEW6432 set "SCHOLIUM_ARCH=%PROCESSOR_ARCHITEW6432%"
if /I "%SCHOLIUM_ARCH%"=="ARM64" if not defined UV_PYTHON if not defined UV_PROJECT_ENVIRONMENT (
  set "UV_PYTHON=cpython-3.12-windows-x86_64-none"
  set "UV_PROJECT_ENVIRONMENT=%LOCALAPPDATA%\Scholium\venv-x64"
  echo Windows ARM64: using x64 Python for PyMuPDF.
)
if not defined UV_PROJECT_ENVIRONMENT set "UV_PROJECT_ENVIRONMENT=%LOCALAPPDATA%\Scholium\venv"
pushd backend || goto :deps
uv sync --frozen
if errorlevel 1 (
  popd
  popd
  pause
  exit /b 1
)
popd
echo Scholium backend: http://127.0.0.1:8420
start "Scholium API - Ctrl+C to stop" /D "%CD%\backend" "%UV_PROJECT_ENVIRONMENT%\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8420
set "GEMINI_API_KEY="
echo Scholium reader: http://127.0.0.1:5178
cd frontend
node node_modules\vite\bin\vite.js --host 127.0.0.1 --port 5178 --strictPort
popd
exit /b %errorlevel%
:deps
echo Install uv and Node.js, then run pnpm install --frozen-lockfile in frontend.
popd
pause
exit /b 1
