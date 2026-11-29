# Prepara o ambiente de DESENVOLVIMENTO do Clipador (Windows). Rode a partir da raiz do projeto:
#   powershell -ExecutionPolicy Bypass -File scripts\instalar.ps1
#
# Quem so quer usar o programa nao precisa disto: basta instalar o Clipador-Setup-<versao>.exe.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Fail([string]$Message) {
    Write-Host ""
    Write-Host "ERRO: $Message" -ForegroundColor Red
    exit 1
}

function Need($cmd, $hint) {
    if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) {
        Write-Host "FALTA: $cmd  ->  $hint" -ForegroundColor Red
        exit 1
    }
}

# Um programa externo (uv, python, npm) que termina com erro nao interrompe o script, nem com
# $ErrorActionPreference = "Stop". Chamado logo depois de cada um, para o script nao chegar ao "Pronto."
# com o ambiente pela metade.
function Check([string]$Passo) {
    if ($LASTEXITCODE -ne 0) {
        Fail "$Passo falhou (codigo $LASTEXITCODE). O ambiente NAO ficou pronto: corrija o problema acima e rode este script de novo."
    }
}

function Invoke-Npm([string]$Folder, [string[]]$NpmArgs) {
    Push-Location (Join-Path $root $Folder)
    try {
        & npm @NpmArgs
    } finally {
        Pop-Location
    }
    Check "'npm $($NpmArgs -join ' ')' na pasta $Folder"
}

Need "ffmpeg" "instale com:  winget install Gyan.FFmpeg"
Need "node" "instale o Node.js 22.12 ou mais novo em https://nodejs.org"
# O Electron que o programa usa (e as ferramentas dele) exige o Node.js 22.12 ou mais novo. Com um Node mais
# antigo o "npm run dev" para em "Electron failed to install correctly", sem dizer que a causa e a versao.
$nodeText = "$(& node --version)".Trim()
$nodeOk = $false
if ($nodeText -match '^v?(\d+)\.(\d+)\.(\d+)') {
    $nodeOk = [version]"$($Matches[1]).$($Matches[2]).$($Matches[3])" -ge [version]"22.12.0"
}
if (-not $nodeOk) {
    Write-Host "FALTA: Node.js 22.12 ou mais novo (instalado: '$nodeText')  ->  atualize em https://nodejs.org" -ForegroundColor Red
    exit 1
}

Write-Host "==> Motor (Python)" -ForegroundColor Cyan
if (-not (Test-Path "backend\.venv\Scripts\python.exe")) {
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        uv venv --python 3.12 backend\.venv
        Check "Criar o ambiente Python (uv venv)"
    } else {
        Need "python" "instale o Python 3.11 ou 3.12 em https://python.org"
        python -m venv backend\.venv
        Check "Criar o ambiente Python (python -m venv)"
    }
}
if (Get-Command uv -ErrorAction SilentlyContinue) {
    uv pip install --python backend\.venv\Scripts\python.exe -r backend\requirements.txt
    Check "Instalar as dependencias do motor (uv pip install)"
} else {
    & backend\.venv\Scripts\python.exe -m pip install --upgrade pip
    Check "Atualizar o pip"
    & backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
    Check "Instalar as dependencias do motor (pip install)"
}

Write-Host "==> Painel" -ForegroundColor Cyan
Invoke-Npm "frontend" @("install")
Invoke-Npm "frontend" @("run", "build")

Write-Host "==> Programa (Electron)" -ForegroundColor Cyan
Invoke-Npm "desktop" @("install")

Write-Host ""
Write-Host "Pronto." -ForegroundColor Green
Write-Host "  Abrir pelo codigo-fonte:   powershell -ExecutionPolicy Bypass -File scripts\iniciar.ps1"
Write-Host "  Gerar o instalador .exe:   powershell -ExecutionPolicy Bypass -File scripts\build_desktop.ps1"
exit 0
