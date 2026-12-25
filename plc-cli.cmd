@echo off
setlocal
set "REPO_ROOT=%~dp0"
if "%REPO_ROOT:~-1%"=="\" set "REPO_ROOT=%REPO_ROOT:~0,-1%"

if defined PYTHONPATH (
  set "PYTHONPATH=%REPO_ROOT%\src;%PYTHONPATH%"
) else (
  set "PYTHONPATH=%REPO_ROOT%\src"
)

set "PYTHON_EXE="
set "PYTHON_CFG=%REPO_ROOT%\.data\python.txt"

rem 1. Explicit user config in .data\python.txt (python.exe path or venv directory)
if exist "%PYTHON_CFG%" (
  call :resolve_config_python "%PYTHON_CFG%" PYTHON_EXE
  if errorlevel 2 goto :cfg_invalid
  if defined PYTHON_EXE goto :run
)

rem 2. Global Python on PATH (skip WindowsApps Store stub; require 64-bit >= 3.11)
rem    Fast path: first python.exe on PATH via cmd built-in; `where` alone costs ~100 ms.
for %%P in (python.exe) do (
  call :check_python "%%~$PATH:P"
  if not errorlevel 1 (
    set "PYTHON_EXE=%%~$PATH:P"
    goto :run
  )
)
for /f "delims=" %%P in ('where python 2^>nul') do (
  call :check_python "%%~fP"
  if not errorlevel 1 (
    set "PYTHON_EXE=%%~fP"
    goto :run
  )
)

rem 3. Global Python via Windows Python Launcher (py)
where py >nul 2>nul
if not errorlevel 1 (
  for /f "delims=" %%P in ('py -3-64 -c "import sys; print(sys.executable)" 2^>nul') do (
    call :check_python "%%~fP"
    if not errorlevel 1 (
      set "PYTHON_EXE=%%~fP"
      goto :run
    )
  )
  for /f "delims=" %%P in ('py -3 -c "import sys; print(sys.executable)" 2^>nul') do (
    call :check_python "%%~fP"
    if not errorlevel 1 (
      set "PYTHON_EXE=%%~fP"
      goto :run
    )
  )
)

rem 4. Fallback to repository-local .venv
if exist "%REPO_ROOT%\.venv\Scripts\python.exe" (
  call :check_python "%REPO_ROOT%\.venv\Scripts\python.exe"
  if not errorlevel 1 (
    set "PYTHON_EXE=%REPO_ROOT%\.venv\Scripts\python.exe"
    goto :run
  )
)

rem 5. No suitable Python interpreter found
echo error[PYTHON_NOT_FOUND]: No suitable Python interpreter found (requires 64-bit Python ^>= 3.11). 1>&2
echo hint: Install 64-bit Python 3.11+ from https://www.python.org/downloads/ (or run: winget install Python.Python.3.12) and add it to PATH. 1>&2
echo hint: To use a custom Python or virtual environment, write its python.exe path or venv directory to "%PYTHON_CFG%" (or create "%REPO_ROOT%\.venv"). 1>&2
endlocal & exit /b 2

:cfg_invalid
echo error[PYTHON_CONFIG_INVALID]: Configured Python in "%PYTHON_CFG%" is missing or incompatible (requires 64-bit Python ^>= 3.11). 1>&2
echo hint: Update "%PYTHON_CFG%" with a valid 64-bit Python 3.11+ executable or venv directory, or delete the file to auto-detect global Python / .venv. 1>&2
endlocal & exit /b 2

:run
rem Pass arguments via the environment: cmd.exe starting python with a long command line
rem (roughly > 300 chars) costs an extra ~0.5 s. No quotes around the assignment, so %* is
rem parsed exactly as it would be on a command line. __main__.py splits and removes it.
set BR_PLC_ARGV=%*
"%PYTHON_EXE%" -m br_plc_toolchain
set "RC=%ERRORLEVEL%"
endlocal & exit /b %RC%

:resolve_config_python
setlocal enabledelayedexpansion
set "CFG_FILE=%~1"
set "OUT_VAR=%~2"
set "RAW="
for /f "usebackq eol=# tokens=*" %%L in ("%CFG_FILE%") do (
  if not defined RAW (
    set "LINE=%%L"
    if not "!LINE:~0,1!"=="#" set "RAW=!LINE!"
  )
)
if not defined RAW (
  endlocal & exit /b 0
)
rem Strip surrounding double quotes
set "RAW=!RAW:"=!"
rem Trim trailing spaces
:trim_right
if not defined RAW (
  endlocal & exit /b 0
)
if "!RAW:~-1!"==" " (
  set "RAW=!RAW:~0,-1!"
  goto :trim_right
)
rem Resolve relative paths against REPO_ROOT
set "CAND=!RAW!"
if not "!CAND:~1,1!"==":" if not "!CAND:~0,2!"=="\\" (
  set "CAND=%REPO_ROOT%\!CAND!"
)
if exist "!CAND!\Scripts\python.exe" (
  set "CAND=!CAND!\Scripts\python.exe"
) else if exist "!CAND!\python.exe" (
  set "CAND=!CAND!\python.exe"
)
call :check_python "!CAND!"
if errorlevel 1 (
  endlocal & exit /b 2
)
for %%F in ("!CAND!") do set "RESOLVED=%%~fF"
endlocal & set "%OUT_VAR%=%RESOLVED%" & exit /b 0

:check_python
setlocal
set "CAND=%~1"
if not defined CAND endlocal & exit /b 1
if not exist "%CAND%" endlocal & exit /b 1
rem Skip Microsoft Store WindowsApps stub
if not "%CAND:\WindowsApps\=%"=="%CAND%" endlocal & exit /b 1
"%CAND%" -c "import sys; raise SystemExit(0 if (sys.version_info >= (3, 11) and sys.maxsize > 2**32) else 1)" >nul 2>nul
set "CHECK_RC=%ERRORLEVEL%"
endlocal & exit /b %CHECK_RC%
