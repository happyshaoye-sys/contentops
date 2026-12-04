@echo off
rem Entry point. All logic lives in launcher.cmd (single source of truth).
rem ASCII only + CRLF: cmd.exe reads .cmd as GBK and needs CRLF, otherwise
rem this wrapper gets mangled (seen as "'uncher.cmd' is not recognized").
cd /d "%~dp0"
call "%~dp0launcher.cmd" %*
exit /b %errorlevel%
