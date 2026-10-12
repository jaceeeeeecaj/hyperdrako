@echo off
rem ko1 launcher for Windows: sets up a private Python on first use, then runs ko1.py.
rem   ko1 diag | ko1 fw ... | ko1 cfg ... | ko1 patch ... | ko1 fetch     (see: ko1 --help)
rem   ko1 setup      redo the one-time setup        ko1 clean    remove the private Python
setlocal
set "HERE=%~dp0"
set "KENV=%HERE%.ko1-env"

if /i "%~1"=="clean" goto do_clean
if /i "%~1"=="setup" goto do_setup
if exist "%KENV%\READY" goto run

:do_setup
echo First run: setting up a private Python in "%KENV%" ^(nothing is installed system-wide^)...
powershell -NoProfile -ExecutionPolicy Bypass -File "%HERE%setup.ps1" -Force
if errorlevel 1 exit /b 1
if not exist "%KENV%\READY" goto setup_failed
if /i "%~1"=="setup" exit /b 0
goto run

:setup_failed
echo.
echo Setup did not complete: "%KENV%\READY" was not created.
echo It needs real Windows PowerShell 5+ and internet access.
echo No PowerShell here ^(e.g. Wine^)? On any machine with Python run:  python3 ko1_setup.py
echo Or copy a ready-made .ko1-env folder next to this file ^(see ko1_setup.py --pack^).
exit /b 1

:run
if not exist "%KENV%\python\python.exe" goto setup_failed
set "PYTHONPATH=%KENV%\lib;%HERE%"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONUTF8=1"
"%KENV%\python\python.exe" -s "%HERE%ko1.py" %*
exit /b %ERRORLEVEL%

:do_clean
if exist "%KENV%" rmdir /s /q "%KENV%"
echo Removed "%KENV%".
exit /b 0
