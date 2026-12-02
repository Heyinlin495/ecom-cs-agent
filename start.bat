@echo off
setlocal EnableExtensions
title Ecom CS Agent - Start
cd /d "%~dp0"

rem ============================================================
rem  E-commerce Agent Customer Service - One-click start
rem  ------------------------------------------------------------
rem  IMPORTANT: keep this file ASCII-only with CRLF line endings.
rem  cmd.exe splits a .bat on CR; a LF-only file makes the parser
rem  cut lines in half ("'s' is not recognized...", broken pip
rem  command). If you edit it, save as ANSI/ASCII with CRLF.
rem  ------------------------------------------------------------
rem  What this script does:
rem    1. Creates .venv and installs requirements.txt on first run
rem    2. Creates .env from .env.example when it is missing
rem    3. Stops project services that are still running
rem    4. Initializes the database and seeds the knowledge base
rem    5. Starts the backend API (which also serves the web UI)
rem    6. Waits for the health check, then opens the pages
rem
rem  Ports: API 8000 (customer page /app/ , agent desk /app/agent.html)
rem  Optional arguments:
rem    nobrowser   do not open browser tabs
rem    dev         start uvicorn with --reload (hot reload on .py edits)
rem ============================================================

set "VENV_DIR=%~dp0.venv"
set "VENV_PY=%~dp0.venv\Scripts\python.exe"
set "API_PORT=8000"
set "OPEN_BROWSER=1"
set "UVICORN_RELOAD="

:parse_args
if "%~1"=="" goto :args_done
if /i "%~1"=="nobrowser" set "OPEN_BROWSER=0"
if /i "%~1"=="dev" set "UVICORN_RELOAD=--reload"
shift
goto :parse_args
:args_done

echo.
echo ============================================================
echo   E-commerce Agent Customer Service - One-Click Start
echo ============================================================
echo.

if not exist "app\main.py" (
    echo [ERROR] app\main.py was not found.
    echo         Please keep start.bat in the project root folder.
    goto :fail
)

rem ---------- 1. Virtual environment and dependencies ----------
if exist "%VENV_PY%" goto :check_deps

echo [SETUP] Creating virtual environment (.venv) ...
set "PY_CMD="
where py >nul 2>&1 && py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1 && set "PY_CMD=py -3"
if not defined PY_CMD (
    where python >nul 2>&1 && python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1 && set "PY_CMD=python"
)
if not defined PY_CMD goto :no_python

%PY_CMD% -m venv "%VENV_DIR%"
if errorlevel 1 goto :venv_failed

call :install_deps
if errorlevel 1 goto :pip_failed
echo [OK] Dependencies installed.
goto :env_ready

:check_deps
rem check imports, not just uvicorn.exe: new deps (alembic, ...) must be installable too
"%VENV_PY%" -c "import fastapi, sqlalchemy, alembic, langgraph" >nul 2>&1
if not errorlevel 1 goto :env_ready
echo [SETUP] Installing missing dependencies ...
call :install_deps
if errorlevel 1 goto :pip_failed
echo [OK] Dependencies installed.

:env_ready
"%VENV_PY%" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if errorlevel 1 (
    echo [ERROR] The Python inside .venv is older than 3.10.
    echo         Delete the .venv folder and run start.bat again.
    goto :fail
)

rem ---------- 2. Environment file ----------
if exist ".env" goto :env_ok
if not exist ".env.example" goto :env_ok
echo [WARN] .env not found - creating it from .env.example ...
copy /y ".env.example" ".env" >nul
echo [WARN] Review .env and set LLM_MODE / API_KEY before using online models.
:env_ok

rem ---------- 3. Make sure the project ports are free ----------
call :ports_in_use
if errorlevel 1 goto :ports_ready

echo [INFO] Project ports are already in use - stopping the running services first ...
if not exist "%~dp0stop.bat" (
    echo [ERROR] Port %API_PORT% is in use and stop.bat was not found.
    echo         Close the service on that port and run start.bat again.
    goto :fail
)
call "%~dp0stop.bat" quiet
ping -n 3 127.0.0.1 >nul 2>&1

:ports_ready
call :ports_in_use
if not errorlevel 1 (
    echo [ERROR] Port %API_PORT% is still in use.
    echo         Run stop.bat or close the conflicting program, then try again.
    goto :fail
)

rem ---------- 4. Database and knowledge base ----------
echo [SETUP] Initializing database ...
"%VENV_PY%" -m app.db.init_db
if errorlevel 1 (
    echo [ERROR] Database initialization failed.
    goto :fail
)
echo [OK] Database ready.

echo [SETUP] Seeding the knowledge base (existing documents are skipped) ...
"%VENV_PY%" scripts\init_knowledge.py
if errorlevel 1 (
    echo [WARN] Knowledge base seeding failed - starting anyway.
) else (
    echo [OK] Knowledge base ready.
)

rem ---------- 5. Start the services ----------
echo.
if defined UVICORN_RELOAD (
    echo [START] Launching backend API on port %API_PORT% ^(reload mode^) ...
) else (
    echo [START] Launching backend API on port %API_PORT% ...
)
start "Ecom CS - API (%API_PORT%)" /d "%~dp0" cmd /k ".venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port %API_PORT% %UVICORN_RELOAD%"

rem Both frontends are served by the API process itself:
rem   customer page  http://127.0.0.1:8000/app/
rem   agent desk     http://127.0.0.1:8000/app/agent.html

rem ---------- 6. Wait for the services to become ready ----------
echo.
echo [WAIT] Waiting for the backend health check (up to 120s) ...
call :wait_http %API_PORT% 120
if errorlevel 1 (
    echo [ERROR] The backend did not become healthy within 120 seconds.
    echo         Check the "Ecom CS - API" window for the error details.
    if exist "%~dp0stop.bat" call "%~dp0stop.bat" quiet >nul 2>&1
    goto :fail
)
echo [OK] Backend is healthy.

rem ---------- 7. Open the frontends ----------
if "%OPEN_BROWSER%"=="1" (
    echo.
    echo Opening the frontends in your default browser ...
    start "" "http://127.0.0.1:%API_PORT%/app/"
    start "" "http://127.0.0.1:%API_PORT%/app/agent.html"
)

echo.
echo ============================================================
echo   All services are running
echo ------------------------------------------------------------
echo   Chat frontend : http://127.0.0.1:%API_PORT%/app/   (native HTML/CSS/JS)
echo   Agent desk    : http://127.0.0.1:%API_PORT%/app/agent.html
echo   API docs      : http://127.0.0.1:%API_PORT%/docs
echo.
echo   Demo accounts:
echo     Customer : alice / 123456
echo     Agent    : agent01 / agent123
echo.
echo   The API runs in its own console window.
echo   Run stop.bat to stop all services.
echo ============================================================
echo.
echo Press any key to close this window (services keep running).
pause >nul
exit /b 0

rem ============================================================
rem  Helpers
rem ============================================================

:install_deps
echo [SETUP] Installing dependencies (first run only, this may take a while) ...
"%VENV_PY%" -m pip install --upgrade pip --disable-pip-version-check >nul 2>&1
"%VENV_PY%" -m pip install -r requirements.txt --disable-pip-version-check
if not errorlevel 1 exit /b 0
rem retry once through a mirror when the default index fails; PIP_INDEX_URL overrides it
if defined PIP_INDEX_URL (
    echo [WARN] Default index failed - retrying with PIP_INDEX_URL ...
    "%VENV_PY%" -m pip install -r requirements.txt --disable-pip-version-check --index-url "%PIP_INDEX_URL%"
) else (
    echo [WARN] Default index failed - retrying with the Tsinghua mirror ...
    "%VENV_PY%" -m pip install -r requirements.txt --disable-pip-version-check --index-url https://pypi.tuna.tsinghua.edu.cn/simple
)
if errorlevel 1 exit /b 1
exit /b 0

:ports_in_use
netstat -ano -p TCP | findstr /i "LISTENING" | findstr /c:":%API_PORT% " >nul 2>&1
if errorlevel 1 exit /b 1
exit /b 0

:wait_http
set /a "_wait=0"
:wait_http_loop
curl -s -o nul -m 3 -w "%%{http_code}" "http://127.0.0.1:%~1/health" 2>nul | findstr /c:"200" >nul
if not errorlevel 1 exit /b 0
set /a "_wait+=1"
if %_wait% GEQ %~2 exit /b 1
ping -n 2 127.0.0.1 >nul 2>&1
goto :wait_http_loop

rem ============================================================
rem  Error handlers
rem ============================================================

:no_python
echo [ERROR] Python 3.10+ was not found on this computer.
echo         Install it from https://www.python.org/downloads/ and run start.bat again.
goto :fail

:venv_failed
echo [ERROR] Failed to create the virtual environment.
goto :fail

:pip_failed
echo [ERROR] Failed to install the Python dependencies.
echo         Check your network connection, or set PIP_INDEX_URL to a mirror:
echo             set PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
goto :fail

:fail
echo.
echo Startup aborted.
echo Press any key to close this window.
pause >nul
exit /b 1
