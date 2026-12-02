@echo off
setlocal
set "REPO_ROOT=%~dp0"
if "%REPO_ROOT:~-1%"=="\" set "REPO_ROOT=%REPO_ROOT:~0,-1%"

if defined BR_PLC_PYTHON (
  set "PY_EXE=%BR_PLC_PYTHON%"
) else if exist "%REPO_ROOT%\.venv\Scripts\python.exe" (
  set "PY_EXE=%REPO_ROOT%\.venv\Scripts\python.exe"
) else (
  set "PY_EXE=python"
)

if defined PYTHONPATH (
  set "PYTHONPATH=%REPO_ROOT%\src;%PYTHONPATH%"
) else (
  set "PYTHONPATH=%REPO_ROOT%\src"
)

"%PY_EXE%" -m br_plc_toolchain %*
set "RC=%ERRORLEVEL%"
endlocal & exit /b %RC%
