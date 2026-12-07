@echo off
REM Actualiza a una version nueva sin perder claves, configuracion, velas ni modelos.
REM Arrastra el ZIP nuevo encima de este archivo (o dejalo en esta carpeta o en Descargas y haz doble clic).
cd /d "%~dp0"
call "%~dp0actualizar.bat" %1
