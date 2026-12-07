@echo off
REM Abre el panel del bot (lo mismo que el acceso directo "Bot de Trading" del Escritorio).
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" goto :abrir
echo.
echo  El bot todavia no esta instalado.
echo  Haz doble clic primero en "1 Instalar - doble clic aqui.bat".
echo.
pause
exit /b 1
:abrir
start "" ".venv\Scripts\pythonw.exe" "%~dp0abrir_panel.pyw"
