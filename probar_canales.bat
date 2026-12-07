@echo off
REM Prueba el metodo de multicanales (como en el video): canal en 5 min, linea de contexto en 15 min.
REM Uso: probar_canales.bat [MONEDA/USDT] [temporalidad] [dias]
REM   Ejemplo: probar_canales.bat DOGE/USDT 5m 180
REM Solo descarga velas publicas y hace un backtest. No abre operaciones.
setlocal
cd /d "%~dp0"
set SYMBOL=%~1
if "%SYMBOL%"=="" set SYMBOL=DOGE/USDT
set TF=%~2
if "%TF%"=="" set TF=5m
set DAYS=%~3
if "%DAYS%"=="" set DAYS=180
title Multicanales %SYMBOL% %TF%
call .venv\Scripts\activate.bat
echo Descargando %DAYS% dias de velas de %TF% de %SYMBOL% (futuros) y probando la estrategia...
echo Puede tardar un par de minutos.
echo.
python main.py canales --symbol %SYMBOL% --market futures --capital 10 --timeframe %TF% --days %DAYS%
echo.
pause
