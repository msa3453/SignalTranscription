@echo off
setlocal
cd /d "%~dp0"

rem Find a suitable Python 3.10+ interpreter
where py >nul 2>&1
if %errorlevel%==0 (
    py -3.12 -c "import sys" >nul 2>&1 && (set "PY=py -3.12") || (set "PY=py -3")
) else (
    set "PY=python"
)

echo Creating virtual environment using %PY% ...
%PY% -m venv .venv
if %errorlevel% neq 0 (
    echo Failed to create virtual environment. Install Python 3.10+ from https://www.python.org
    pause
    exit /b 1
)

.venv\Scripts\python -m pip install --upgrade pip

rem Detect NVIDIA GPU to optionally install CUDA 12 runtime libraries
nvidia-smi -L >nul 2>&1
if %errorlevel%==0 (
    echo NVIDIA GPU detected; installing with CUDA acceleration...
    .venv\Scripts\python -m pip install -e ".[cuda]"
) else (
    echo No NVIDIA GPU detected; installing CPU version...
    .venv\Scripts\python -m pip install -e .
)

echo.
echo Checking / installing open-source signal-cli...
.venv\Scripts\signal-transcriber setup

echo.
echo Running environment check...
.venv\Scripts\signal-transcriber doctor

echo.
echo Setup done!
echo   1. Link your Signal account once: .venv\Scripts\signal-transcriber link
echo   2. Start the bot:                 Start Signal bot.bat
echo   3. Or watch Downloads:            Start watcher.bat
pause
