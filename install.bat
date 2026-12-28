@echo off
chcp 65001 >nul
REM Stellabor setup: double-click this file. The work is done by install.ps1 in the same folder.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"
pause
