@echo off
rem Drag one or more audio files onto this file.
cd /d "%~dp0"
.venv\Scripts\python transcribe.py %*
