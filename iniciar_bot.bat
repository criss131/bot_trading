@echo off
REM Uso: iniciar_bot.bat SOL/USDT [modo] [capital] [mercado]
REM   modo: dry-run (por defecto) | testnet | live
REM   mercado: spot (por defecto) | futures
REM   Ejemplo: iniciar_bot.bat SOL/USDT live 50 futures
REM Para varias monedas, abre una ventana por cada una.

setlocal
cd /d "%~dp0"
if "%~1"=="" (
  echo Uso: iniciar_bot.bat MONEDA/USDT [dry-run^|testnet^|live] [capital] [spot^|futures]
  exit /b 1
)
set SYMBOL=%~1
set MODE=%~2
if "%MODE%"=="" set MODE=dry-run
set CAPITAL=%~3
set MARKET=%~4
if "%MARKET%"=="" set MARKET=spot

set EXTRA=
if /I "%MODE%"=="live" set EXTRA=--live
if not "%CAPITAL%"=="" set EXTRA=%EXTRA% --capital %CAPITAL%

title Bot %SYMBOL% (%MARKET%, %MODE%)
call .venv\Scripts\activate.bat
python main.py auto --symbol %SYMBOL% --mode %MODE% --market %MARKET% %EXTRA%
pause
