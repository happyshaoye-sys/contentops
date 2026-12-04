@echo off
rem Group-store browser launcher.
rem Loads the content-ops extension via --load-extension on every start, so Chrome never
rem gets stuck in the "extension changed, needs reload" disabled state.
rem ASCII only: cmd.exe reads this file as GBK and mangles non-ASCII bytes.
setlocal
set "PROFILE=Profile 5"
set "EXT=%~dp0product-page-extension"
set "CHROME=C:\Program Files\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME%" (
  echo Chrome not found: %CHROME%
  exit /b 1
)
if not exist "%EXT%\manifest.json" (
  echo Extension not found: %EXT%
  exit /b 1
)
start "" "%CHROME%" --profile-directory="%PROFILE%" --load-extension="%EXT%" %*
endlocal
