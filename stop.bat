@echo off
setlocal EnableExtensions
if /i not "%~1"=="quiet" title Ecom CS Agent - Stop
cd /d "%~dp0"

rem ============================================================
rem  E-commerce Agent Customer Service - One-click stop
rem  ------------------------------------------------------------
rem  Stops the backend API (port 8000) started by start.bat,
rem  and closes its console window. The web UI is served by
rem  the same process (http://127.0.0.1:8000/app/), so nothing
rem  else needs stopping.
rem
rem  Usage:
rem    stop.bat          double-click (keeps the window open)
rem    stop.bat quiet    silent mode, used by start.bat
rem ============================================================

if /i "%~1"=="quiet" goto :banner_done
echo.
echo ============================================================
echo   E-commerce Agent Customer Service - One-Click Stop
echo ============================================================
echo.
:banner_done

echo [STOP] Looking for running project services ...

powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='SilentlyContinue'; $ids=@(); $procs=Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq 'python.exe' -or $_.Name -eq 'cmd.exe' -or $_.Name -eq 'uvicorn.exe') -and $_.CommandLine -match 'uvicorn[^ ]*\s+app\.main:app' }; foreach ($p in $procs) { $ids += [int]$p.ProcessId }; foreach ($port in 8000) { foreach ($c in @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)) { if ($c.OwningProcess) { $ids += [int]$c.OwningProcess } } }; $ids = @($ids | Sort-Object -Unique); if ($ids.Count -eq 0) { Write-Host '[INFO] No running project services were found.' -ForegroundColor Yellow } else { foreach ($procId in $ids) { taskkill /PID $procId /T /F 2>&1 | Out-Null }; Start-Sleep -Milliseconds 700; $left = @($ids | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue }); if ($left.Count -eq 0) { Write-Host ('[OK] Stopped {0} process(es).' -f $ids.Count) -ForegroundColor Green } else { Write-Host ('[WARN] Could not stop PID(s): ' + ($left -join ', ')) -ForegroundColor Yellow } }"

echo.
if /i "%~1"=="quiet" exit /b 0
echo Press any key to close this window.
pause >nul
exit /b 0
