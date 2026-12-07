@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "REPO=https://github.com/criss131/bot_trading.git"

where git >nul 2>&1
if errorlevel 1 (
  echo Falta Git. Instalalo desde https://git-scm.com/download/win ^(todo por defecto^) y vuelve a abrir este archivo.
  pause & exit /b 1
)

if not exist ".git" (
  git init -b main >nul
  git remote add origin %REPO%
)
git config user.name >nul 2>&1 || git config user.name "criss131"
git config user.email >nul 2>&1 || git config user.email "criss131@users.noreply.github.com"

git add -A

rem Seguridad: si algo personal quedo en la lista, se cancela sin subir nada.
for %%F in (.env config.yaml) do (
  git ls-files --error-unmatch "%%F" >nul 2>&1 && (
    echo CANCELADO: %%F iba a subirse. Revisa el .gitignore.
    git reset -q
    pause & exit /b 1
  )
)
for %%D in (data models state logs backups videos archivo .venv) do (
  for /f %%L in ('git ls-files "%%D/" 2^>nul') do (
    echo CANCELADO: la carpeta %%D iba a subirse. Revisa el .gitignore.
    git reset -q
    pause & exit /b 1
  )
)

echo Archivos que se suben:
git status --short
echo.
set /p OK=Escribe SI para subirlos:
if /i not "%OK%"=="SI" (git reset -q & echo No se subio nada. & pause & exit /b 0)

git commit -q -m "Bot de trading v%DATE%" || echo (sin cambios nuevos para commit)
echo Subiendo... si se abre el navegador, entra con la cuenta criss131.
git push -u origin main
if errorlevel 1 (
  echo.
  echo No se pudo subir. Si GitHub dice "rejected", el repositorio ya tenia archivos: avisale a Claude.
  pause & exit /b 1
)
echo.
echo Listo: %REPO:.git=%
pause
