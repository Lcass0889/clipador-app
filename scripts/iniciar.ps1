# Abre o Clipador a partir do codigo-fonte (modo de desenvolvimento), ja como programa de Windows.
# Para o uso normal, instale o Clipador-Setup-<versao>.exe gerado por scripts\build_desktop.ps1.
#   powershell -ExecutionPolicy Bypass -File scripts\iniciar.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

if (-not (Test-Path (Join-Path $root "backend\.venv\Scripts\python.exe")) -or
    -not (Test-Path (Join-Path $root "desktop\node_modules")) -or
    -not (Test-Path (Join-Path $root "frontend\dist\index.html"))) {
    Write-Host "Ambiente incompleto. Rode primeiro:  powershell -ExecutionPolicy Bypass -File scripts\instalar.ps1" -ForegroundColor Red
    exit 1
}
Set-Location (Join-Path $root "desktop")
npm run dev
