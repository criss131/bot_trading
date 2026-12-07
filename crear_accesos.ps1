# Crea el acceso directo "Bot de Trading" en el Escritorio y en el menu Inicio.
param([string]$Root = $PSScriptRoot)

$pythonw = Join-Path $Root '.venv\Scripts\pythonw.exe'
$launcher = Join-Path $Root 'abrir_panel.pyw'
$icon = Join-Path $Root 'assets\bot.ico'

if (-not (Test-Path $pythonw)) { Write-Error "No existe $pythonw. Ejecuta instalar.bat primero."; exit 1 }

$shell = New-Object -ComObject WScript.Shell
$places = @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))

foreach ($dir in $places) {
    if (-not $dir) { continue }
    $path = Join-Path $dir 'Bot de Trading.lnk'
    $lnk = $shell.CreateShortcut($path)
    $lnk.TargetPath = $pythonw
    $lnk.Arguments = '"' + $launcher + '"'
    $lnk.WorkingDirectory = $Root
    $lnk.IconLocation = $icon + ',0'
    $lnk.Description = 'Panel de control del bot de trading'
    $lnk.Save()
    Write-Host "Acceso directo creado: $path"
}
