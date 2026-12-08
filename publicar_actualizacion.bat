@echo off
REM Publica en GitHub la version nueva del bot (solo para quien lo mantiene).
setlocal
chcp 65001 >nul
cd /d "%~dp0"
title Publicar actualizacion
if exist ".venv\Scripts\python.exe" (".venv\Scripts\python.exe" publicar.py) else (python publicar.py)
echo.
pause
