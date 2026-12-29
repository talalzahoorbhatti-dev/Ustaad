@echo off
setlocal
cd /d "%~dp0"
title Ustaad
set "PY=py -3"
%PY% -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>&1
if errorlevel 1 set "PY=python"
%PY% -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>&1
if errorlevel 1 (
    echo Ustaad needs Python 3.11 or newer.
    echo Install Python from https://www.python.org/downloads/ and run this file again.
    pause
    exit /b 1
)
if exist "Ustaad.pyz" (
    %PY% "Ustaad.pyz"
    goto end
)
if not exist ".venv\Scripts\python.exe" (
    echo Setting up Ustaad in this folder...
    %PY% -m venv .venv
    if errorlevel 1 goto failure
)
".venv\Scripts\python.exe" -c "import pypdf" >nul 2>&1
if errorlevel 1 (
    echo Installing the PDF reader. This first step needs internet access.
    ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check pypdf==6.21.4
    if errorlevel 1 goto failure
)
".venv\Scripts\python.exe" "ustaad.py"
:end
if errorlevel 1 goto failure
exit /b 0
:failure
echo Ustaad could not start. Read the message above for details.
pause
exit /b 1
