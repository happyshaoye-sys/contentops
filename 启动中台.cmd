@echo off
rem ============================================================
rem  Content Ops Console launcher (ASCII only on purpose:
rem  cmd.exe reads this file as GBK, non-ASCII bytes get mangled)
rem
rem  Usage:
rem    "????.cmd"            -> start server (if needed) + open GUI in Chrome
rem    "????.cmd" server     -> start server only, do not touch Chrome
rem    "????.cmd" browser    -> server must be running already; just open Chrome
rem    "????.cmd" stop       -> stop the server (kills python running server.py)
rem
rem  Note: "stop" is an ARGUMENT, not a file name - run it from cmd, e.g.
rem        launcher.cmd stop      (double-clicking cannot pass arguments)
rem ============================================================
setlocal enabledelayedexpansion
set "ROOT=%~dp0"
set "MODE=%~1"
set "PORT=18765"
set "BASE=http://127.0.0.1:%PORT%/"

rem ---- stop mode: no python needed, go straight to the stop branch ----
if /i "%MODE%"=="stop" goto :stop

rem ---- pick a python that exists ----
set "PY="
if exist "D:\python\python.exe" set "PY=D:\python\python.exe"
if not defined PY if exist "%ROOT%.venv\Scripts\python.exe" set "PY=%ROOT%.venv\Scripts\python.exe"
if not defined PY (
  where python >nul 2>&1 && set "PY=python"
)
if not defined PY (
  echo [FAIL] python not found. Install it or set PY path in this script.
  timeout /t 8 >nul 2>&1
  exit /b 1
)

rem ---- is the server already up? ----
set "UP="
powershell -NoProfile -Command "try{ $r=Invoke-WebRequest -Uri '%BASE%api/health' -TimeoutSec 2 -UseBasicParsing; if($r.StatusCode -eq 200){exit 0} }catch{}; exit 1" >nul 2>&1
if not errorlevel 1 set "UP=1"

if /i "%MODE%"=="browser" goto :openonly

if defined UP (
  echo [OK] server already running on port %PORT%
  goto :after_server
)

echo [..] starting server with %PY%
powershell -NoProfile -Command "Start-Process -FilePath '%PY%' -ArgumentList @('%ROOT%server.py') -WorkingDirectory '%ROOT%' -WindowStyle Hidden -RedirectStandardOutput '%ROOT%data\server.out.log' -RedirectStandardError '%ROOT%data\server.err.log'"

echo [..] waiting for health check
powershell -NoProfile -Command "for($i=0;$i -lt 60;$i++){ try{ $r=Invoke-WebRequest -Uri '%BASE%api/health' -TimeoutSec 2 -UseBasicParsing; if($r.StatusCode -eq 200){exit 0} }catch{}; Start-Sleep -Milliseconds 500 }; exit 1" >nul 2>&1
if errorlevel 1 (
  echo [FAIL] server did not become healthy in time.
  echo        check the minimized window "contentops-server" for the traceback.
  echo        data\server.lock means another console already owns the data dir.
  timeout /t 8 >nul 2>&1
  exit /b 1
)
echo [OK] server healthy

:after_server
powershell -NoProfile -Command "try{ $h=Invoke-WebRequest -Uri '%BASE%api/health' -TimeoutSec 3 -UseBasicParsing; $i=Invoke-WebRequest -Uri '%BASE%api/rpa/info' -TimeoutSec 3 -UseBasicParsing; $h.Content; ''; $i.Content }catch{ Write-Host 'status query failed' }"

if /i "%MODE%"=="server" (
  echo.
  echo Server only mode. Open %BASE% when ready.
  exit /b 0
)

:openonly
if /i "%MODE%"=="browser" (
  powershell -NoProfile -Command "try{ $r=Invoke-WebRequest -Uri '%BASE%api/health' -TimeoutSec 2 -UseBasicParsing }catch{ exit 1 }" >nul 2>&1
  if errorlevel 1 (
    echo [FAIL] server is not running. run: "????.cmd" first.
    timeout /t 8 >nul 2>&1
    exit /b 1
  )
)

rem ---- launch Chrome with the execution extension (same as ?????.cmd) ----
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

rem material center tab is handy for the attach chain; drop the second URL if unwanted
start "" "%CHROME%" --profile-directory="%PROFILE%" --load-extension="%EXT%" "%BASE%" "https://qn.taobao.com/home.htm/material-center/material-management?tab=basic"

echo.
echo [DONE] GUI: %BASE%
echo        If the extension shows as outdated, reload it in chrome://extensions once.
exit /b 0

:stop
rem ---- only kill python/pythonw whose command line mentions server.py ----
echo [..] stopping contentops server
powershell -NoProfile -Command "$found=$false; Get-CimInstance Win32_Process -Filter \"Name='python.exe' or Name='pythonw.exe'\" | Where-Object { $_.CommandLine -and $_.CommandLine -match 'server\.py' } | ForEach-Object { $found=$true; Write-Host ('  kill PID ' + $_.ProcessId); Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; if(-not $found){ Write-Host '  none running' }"
if exist "%ROOT%data\server.lock" del /q "%ROOT%data\server.lock" >nul 2>&1
echo [OK] stopped
exit /b 0
