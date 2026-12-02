@echo off
setlocal
cd /d "%~dp0.."
rem ============================================================
rem  Remove leftover test data under data\
rem  (keeps app.db, chroma_v2, backup, uploads and logs)
rem  Run stop.bat first so no file is locked.
rem ============================================================
if exist "data\chroma_test" rmdir /s /q "data\chroma_test"
for /d %%D in (data\chroma-pytest-*) do rmdir /s /q "%%D"
if exist "data\test.db" del /q "data\test.db"
del /q "data\test-pytest-*.db" 2>nul
echo [OK] Test leftovers removed.
pause
