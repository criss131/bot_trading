@echo off
REM Transcribe a texto los videos de la carpeta "videos" y crea un .txt por video.
cd /d "%~dp0"
title Transcribir videos
if not exist ".venv\Scripts\python.exe" goto :novenv

".venv\Scripts\python.exe" -c "import faster_whisper" 2>nul
if errorlevel 1 goto :install
goto :run

:install
echo Instalando el reconocimiento de voz, solo la primera vez...
".venv\Scripts\python.exe" -m pip install faster-whisper
if errorlevel 1 goto :fail

:run
".venv\Scripts\python.exe" transcribir.py %*
if errorlevel 1 goto :fail
echo.
echo Listo. Los textos quedaron en la carpeta videos, archivos .txt
goto :end

:novenv
echo No encuentro el entorno .venv. Ejecuta primero instalar.bat
goto :end

:fail
echo.
echo ERROR: algo fallo. Copia los mensajes de arriba y pegalos en el chat.

:end
echo.
pause
