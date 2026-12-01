@echo off
title Signal transcriber bot
chcp 65001 >nul
cd /d "%~dp0"
:loop
.venv\Scripts\python signal_bot.py %*
if %errorlevel%==0 exit /b 0
echo.
echo Bot stopped unexpectedly (exit %errorlevel%). Restarting in 30 seconds - close this window to stop it for good.
timeout /t 30 /nobreak >nul
goto loop
