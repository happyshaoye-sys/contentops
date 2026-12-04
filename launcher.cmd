@echo off
rem ============================================================
rem  Content Ops Console launcher.
rem  ASCII only on purpose: cmd.exe reads this file as GBK and
rem  non-ASCII bytes get mangled. Keep all text here ASCII.
rem
rem  Usage:
rem    launcher             -> start server (if needed) + open GUI in Chrome
rem    launcher server      -> start server only, do not touch Chrome
rem    launcher browser     -> server must be running already; only open Chrome
rem    launcher stop        -> stop the server
rem ============================================================
setlocal enabledelayedexpansion
cd /d "%~dp0"
set "ROOT=%~dp0"
set "MODE=%~1"
set "PORT=18765"
set "BASE=http://127.0.0.1:%PORT%/"
set "HEALTH=%BASE%api/health"

if /i "%MODE%"=="stop" goto :stop

rem ---- python ----
set "PY="
if exist "D:\python\python.exe" set "PY=D:\python\python.exe"
if not defined PY if exist "%ROOT%.venv\Scripts\python.exe" set "PY=%ROOT%.venv\Scripts\python.exe"
if not defined PY (
  for /f "delims=" %%P in ('where python 2^>nul') do if not defined PY set "PY=%%P"
)
if not defined PY (
  echo [FAIL] python not found.
  echo        Install Python 3.11+ with "Add python.exe to PATH", then reopen this window.
  echo        Or edit this file and set PY to your python.exe path.
  goto :bail
)

rem ---- data dir must exist before log redirection ----
if not exist "%ROOT%data" mkdir "%ROOT%data" >nul 2>&1

rem ---- dependencies (every hard import at start-up) ----
set "MISSING="
for %%M in (flask werkzeug PIL imageio_ffmpeg) do (
  "%PY%" -c "import %%M" >nul 2>&1
  if errorlevel 1 set "MISSING=!MISSING! %%M"
)
if defined MISSING (
  echo [FAIL] python packages missing:!MISSING!
  echo        python in use: "%PY%"
  echo        install with: "%PY%" -m pip install -r "%ROOT%requirements.txt"
  echo.
  "%PY%" -m pip --version >nul 2>&1
  if errorlevel 1 (
    echo [FAIL] this python has no pip. Install pip, or set PY in this file to another python.
    goto :bail
  )
  set "ANSWER="
  set /p "ANSWER=Install them now? [Y/n] "
  if /i "!ANSWER!"=="n" goto :bail
  echo [..] installing dependencies, this can take a few minutes
  "%PY%" -m pip install -r "%ROOT%requirements.txt"
  if errorlevel 1 (
    echo [FAIL] pip install failed. Check network / proxy / mirror, then run it again.
    goto :bail
  )
  echo [OK] dependencies installed
)

rem ---- already running? ----
call :probe
if not errorlevel 1 (
  echo [OK] server already running on port %PORT%
  goto :after_server
)
if /i "%MODE%"=="browser" goto :not_running

rem ---- start hidden (cmd-native redirection; no PowerShell dependency) ----
echo [..] starting server (hidden), logs go to data\server.out.log / data\server.err.log
set "PYW=%PY%"
for %%D in ("%PY%") do if exist "%%~dpDpythonw.exe" set "PYW=%%~dpDpythonw.exe"
start "" /b "%PYW%" "%ROOT%server.py" >> "%ROOT%data\server.out.log" 2>> "%ROOT%data\server.err.log"

echo [..] waiting for health check (up to 60s)
set /a TRIES=0
:wait
call :probe
if not errorlevel 1 goto :healthy
set /a TRIES+=1
if %TRIES% GEQ 120 goto :unhealthy
rem surface a hard crash immediately instead of waiting the full minute
if exist "%ROOT%data\server.err.log" (
  for %%S in ("%ROOT%data\server.err.log") do if %%~zS GTR 0 if %TRIES% GEQ 6 goto :unhealthy
)
<nul set /p "=."
powershell -NoProfile -Command "Start-Sleep -Milliseconds 500" >nul 2>&1
goto :wait

:healthy
echo.
echo [OK] server healthy
goto :after_server

:unhealthy
echo.
echo [FAIL] server did not become healthy.
echo        ---- data\server.err.log (last 15 lines) ----
if exist "%ROOT%data\server.err.log" (
  powershell -NoProfile -Command "Get-Content '%ROOT%data\server.err.log' -Tail 15" 2>nul
) else (
  echo        (no err log: the server process never started)
)
echo        ---- checks ----
echo        * is python 3.11+ installed?  run: "%PY%" --version
echo        * are packages installed?     run: "%PY%" -m pip install -r requirements.txt
echo        * is port %PORT% used by something else? run: netstat -ano ^| findstr %PORT%
echo        * data\server.lock means another launcher already owns the data dir.
goto :bail

:after_server
powershell -NoProfile -Command "try{ (Invoke-WebRequest -Uri '%HEALTH%' -TimeoutSec 3 -UseBasicParsing).Content }catch{ Write-Host 'status query failed' }" 2>nul
if /i "%MODE%"=="server" (
  echo.
  echo Server only. Open %BASE% when ready.
  exit /b 0
)
goto :openchrome

:not_running
echo [FAIL] server is not running. Run this script without arguments first.
goto :bail

:openchrome
set "PROFILE=Profile 5"
set "EXT=%ROOT%product-page-extension"
set "CHROME=C:\Program Files\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME%" (
  echo [WARN] chrome not found: %CHROME%
  echo        open %BASE% manually.
  exit /b 0
)
if not exist "%EXT%\manifest.json" (
  echo [WARN] extension folder missing: %EXT%
  start "" "%CHROME%" --profile-directory="%PROFILE%" "%BASE%"
  exit /b 0
)
start "" "%CHROME%" --profile-directory="%PROFILE%" --load-extension="%EXT%" "%BASE%" "https://qn.taobao.com/home.htm/material-center/material-management?tab=basic"
echo.
echo [DONE] GUI: %BASE%
echo        Login with the password in data\first-login.txt (admin account).
exit /b 0

:bail
echo.
pause
exit /b 1

:probe
powershell -NoProfile -Command "try{ $r=Invoke-WebRequest -Uri '%HEALTH%' -TimeoutSec 2 -UseBasicParsing; if($r.StatusCode -eq 200){exit 0} }catch{}; exit 1" >nul 2>&1
exit /b %errorlevel%

:stop
echo [..] stopping contentops server
powershell -NoProfile -Command "$found=$false; Get-CimInstance Win32_Process -Filter \"Name='python.exe' or Name='pythonw.exe'\" | Where-Object { $_.CommandLine -and $_.CommandLine -match 'server\.py' } | ForEach-Object { $found=$true; Write-Host ('  kill PID ' + $_.ProcessId); Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; if(-not $found){ Write-Host '  none running' }"
if exist "%ROOT%data\server.lock" del /q "%ROOT%data\server.lock" >nul 2>&1
echo [OK] stopped
exit /b 0
