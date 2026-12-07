@echo off
REM Compara cada cuanto decidir con velas de 4h: 4 horas, 1 hora, 30 min y 5 min.
REM Uso: comparar_decision.bat [MONEDA/USDT ...]
REM   Ejemplo: comparar_decision.bat DOGE/USDT ENA/USDT LINK/USDT
REM Solo descarga velas publicas, entrena y hace backtests. No abre operaciones.
REM Con 5 min la primera descarga es de ~3 anos de velas de 5m por moneda: puede tardar 10-20 min en total.
setlocal
cd /d "%~dp0"
set MONEDAS=%*
if "%MONEDAS%"=="" set MONEDAS=DOGE/USDT ENA/USDT LINK/USDT
title Comparar cada cuanto decidir
call .venv\Scripts\activate.bat
echo Comparando %MONEDAS% (futuros, 20 USDT, velas de 4h)...
echo.
python main.py comparar --monedas %MONEDAS% --decisiones 240 60 30 5 --capital 20 --market futures
echo.
echo Tambien quedo guardado en logs\comparar_decision.txt
pause
