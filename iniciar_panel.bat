@echo off
REM Abre el panel en su propia ventana (igual que el icono del escritorio).
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo Primero ejecuta instalar.bat
  pause
  exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" "%~dp0abrir_panel.pyw"
