@echo off
rem Start ghInstaller with the first suitable Python (3.8+ with tkinter).
setlocal
cd /d "%~dp0"

set "CHECK=import sys, tkinter; sys.exit(0 if sys.version_info >= (3, 8) else 1)"
set "PY="
for %%V in (3.12 3.13 3.11 3.10 3.14 3.9 3.8) do (
    if not defined PY (
        py -%%V -c "%CHECK%" >nul 2>nul && set "PY=py -%%V"
    )
)
if not defined PY (
    python -c "%CHECK%" >nul 2>nul && set "PY=python"
)
if not defined PY (
    echo ghInstaller needs Python 3.8 or newer with tkinter, and none was found.
    echo Install Python 3.12 from https://www.python.org/downloads/windows/
    echo and tick "Add python.exe to PATH", then run this again.
    pause
    exit /b 1
)

rem The windowless Python (pyw / pythonw) lets this console close while the app
rem runs; errors then appear in a dialog and in ghinstaller.log. Batch files wait
rem for GUI programs, so its exit code can be tested like the console one.
set "PYW="
if "%PY:~0,3%"=="py " (
    pyw %PY:~3% -c "%CHECK%" >nul 2>nul && set "PYW=pyw %PY:~3%"
) else (
    pythonw -c "%CHECK%" >nul 2>nul && set "PYW=pythonw"
)
rem "ghInstaller.bat --console" keeps the console (useful for troubleshooting).
if /i "%~1"=="--console" set "PYW="

rem Each launch is ONE line: cmd parses a whole line before running it, so this
rem stays safe even if ghInstaller updates this .bat file while it is running.
if defined PYW (start "" %PYW% ghinstaller.py & exit /b)
(%PY% ghinstaller.py || pause) & exit /b
