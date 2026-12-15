@echo off
setlocal
set "REPO_ROOT=%~dp0"
if "%REPO_ROOT:~-1%"=="\" set "REPO_ROOT=%REPO_ROOT:~0,-1%"

if defined PYTHONPATH (
  set "PYTHONPATH=%REPO_ROOT%\src;%PYTHONPATH%"
) else (
  set "PYTHONPATH=%REPO_ROOT%\src"
)

if defined BR_PLC_PYTHON goto :use_env
if exist "%REPO_ROOT%\.venv\Scripts\python.exe" goto :use_venv
where py >nul 2>nul
if %ERRORLEVEL%==0 goto :use_py
python -m br_plc_toolchain %*
goto :done

:use_env
"%BR_PLC_PYTHON%" -m br_plc_toolchain %*
goto :done

:use_venv
"%REPO_ROOT%\.venv\Scripts\python.exe" -m br_plc_toolchain %*
goto :done

:use_py
py -3 -m br_plc_toolchain %*
goto :done

:done
set "RC=%ERRORLEVEL%"
endlocal & exit /b %RC%
