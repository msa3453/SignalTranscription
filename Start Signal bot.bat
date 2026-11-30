@echo off
title Signal transcriber bot
chcp 65001 >nul
cd /d "%~dp0"
:loop
.venv\Scripts\python signal_bot.py %*
echo.
echo Bot stopped. Restarting in 30 seconds - close this window to stop it for good.
timeout /t 30 /nobreak >nul
goto loop
