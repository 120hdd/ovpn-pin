@echo off
setlocal
if /I not "%~1"=="diagnose" goto usage
if /I not "%~2"=="patt" goto usage
set "DIAG_ROOT=%~dp0.."
if exist "%~dp0core\ovpn-diagnose.py" set "DIAG_ROOT=%~dp0"
if not exist "%DIAG_ROOT%\core\ovpn-diagnose.py" goto usage
if not exist "%DIAG_ROOT%\.state\tunnel.json" if exist "%LOCALAPPDATA%\Relay\.state\tunnel.json" set "OVPN_DIAG_DATA_DIR=%LOCALAPPDATA%\Relay"
py -3 "%DIAG_ROOT%\core\ovpn-diagnose.py" %*
exit /b %ERRORLEVEL%
:usage
echo Usage: windows\ovpn.cmd diagnose patt [ab^|--dry-run^|--verify-upload]
exit /b 2
