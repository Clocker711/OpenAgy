@echo off
setlocal
cd /d "%~dp0"
if not exist "antigravity-context-viewer\cli.js" (
    echo [*] Initializing antigravity-context-viewer submodule...
    git submodule update --init --recursive
)
set "PY_CMD=python"
where python >nul 2>&1 || set "PY_CMD=py -3"
%PY_CMD% "%~dp0launcher.py" --auto-fix %*
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [!] Launcher exited with error code %EXIT_CODE%.
    pause
)
exit /b %EXIT_CODE%
