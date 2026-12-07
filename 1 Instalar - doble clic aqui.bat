@echo off
REM Paso 1: instala el bot (solo la primera vez). Al terminar crea el acceso directo "Bot de Trading" en el Escritorio.
cd /d "%~dp0"
set "P=%~dp0"
if /I not "%P:\Temp\=%"=="%P%" goto :zip
if /I not "%P:.zip\=%"=="%P%" goto :zip
goto :instalar
:zip
echo.
echo  Estas abriendo el archivo desde DENTRO del ZIP.
echo  Primero descomprimelo: clic derecho en el ZIP - "Extraer todo" - escribe C:\ como destino
echo  y luego abre "1 Instalar - doble clic aqui" desde esa carpeta.
echo.
pause
exit /b 1
:instalar
call "%~dp0instalar.bat"
