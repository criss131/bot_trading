@echo off
REM Arma el ZIP para pasarle el bot o una actualizacion a otra persona (sin tus claves ni tus datos).
cd /d "%~dp0"
".venv\Scripts\python.exe" empaquetar.py
echo.
echo  El ZIP quedo en la carpeta dist. Si la otra persona ya tiene el bot, que lo arrastre encima de actualizar.bat.
start "" "%~dp0dist"
pause
