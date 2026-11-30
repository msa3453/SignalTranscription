@echo off
title Signal voice transcriber
cd /d "%~dp0"
.venv\Scripts\python transcribe.py %*
pause
