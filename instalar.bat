@echo off
REM ============================================================
REM  Instalador del Bot de Trading (ejecutar UNA sola vez)
REM  - Crea el entorno de Python (.venv) e instala dependencias
REM  - Crea el archivo .env a partir de .env.example
REM  - Crea el acceso directo "Bot de Trading" en el Escritorio
REM    y en el menu Inicio
REM ============================================================
setlocal EnableExtensions
cd /d "%~dp0"
REM  instalar.bat --auto  -> sin preguntas (abre el panel al terminar)
set "AUTO="
if /I "%~1"=="--auto" set "AUTO=1"
title Instalador - Bot de Trading
echo.
echo  ===== Instalador del Bot de Trading =====
echo.

REM --- 1. Buscar Python 3.10 o superior ---
set "PY="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set "PY=py -3"
if not defined PY (
    python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set "PY=python"
)
if not defined PY goto :nopython
for /f "delims=" %%v in ('%PY% --version') do echo  [OK] %%v encontrado

REM --- 2. Entorno virtual ---
if not exist ".venv\Scripts\python.exe" (
    echo  Creando entorno virtual .venv ...
    %PY% -m venv .venv || goto :fail
)
echo  [OK] Entorno virtual listo

REM --- 3. Dependencias ---
echo  Instalando dependencias (puede tardar unos minutos la primera vez)...
".venv\Scripts\python.exe" -m pip install --upgrade pip --quiet || goto :fail
".venv\Scripts\python.exe" -m pip install -r requirements.txt --quiet || goto :fail
echo  [OK] Dependencias instaladas

REM --- 4. Archivo .env ---
if not exist ".env" (
    copy ".env.example" ".env" >nul
    echo  [OK] Archivo .env creado ^(pon tus claves en el panel, pestana Conexion^)
) else (
    echo  [OK] Archivo .env ya existia, no se toco
)

REM --- 4b. Configuracion (solo si no existe: nunca se pisa la tuya) ---
if not exist "config.yaml" copy "config.default.yaml" "config.yaml" >nul

REM --- 5. Accesos directos ---
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0crear_accesos.ps1" || goto :fail

echo.
echo  ===== Listo =====
echo  Desde ahora abre "Bot de Trading" desde tu Escritorio o el menu Inicio.
echo  Abriendo el panel...
start "" ".venv\Scripts\pythonw.exe" "%~dp0abrir_panel.pyw"
goto :end

:nopython
echo  [!] No se encontro Python 3.10 o superior.
echo.
if defined AUTO goto :end
choice /C SN /M " Instalar Python 3.12 ahora con winget (oficial de Microsoft)"
if errorlevel 2 (
    echo  Descargalo de https://www.python.org/downloads/ ^(marca "Add python.exe to PATH"^)
    echo  y vuelve a ejecutar instalar.bat
    goto :end
)
winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
echo.
echo  Cuando termine, CIERRA esta ventana y vuelve a ejecutar instalar.bat
goto :end

:fail
echo.
echo  [ERROR] Algo fallo en la instalacion. Revisa los mensajes de arriba.

:end
echo.
if not defined AUTO pause
endlocal
