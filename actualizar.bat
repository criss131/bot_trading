@echo off
REM Actualiza el bot sin perder claves, configuracion, velas ni modelos entrenados.
REM Uso: arrastra el ZIP nuevo (BotTrading...zip) encima de este archivo,
REM      o dejalo en esta carpeta / en Descargas y haz doble clic aqui.
setlocal
cd /d "%~dp0"
title Actualizar el bot
if not exist ".venv\Scripts\python.exe" (
  echo  Primero instala el bot con instalar.bat
  pause
  exit /b 1
)
echo  Cierra el panel antes de continuar (los bots deben estar detenidos).
pause
".venv\Scripts\python.exe" actualizar.py %1
echo.
pause
