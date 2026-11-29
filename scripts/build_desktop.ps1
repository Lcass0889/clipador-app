# Gera o Clipador para Windows (docs\desktop-contrato.md, secao 9). Rode a partir de qualquer pasta:
#
#   powershell -ExecutionPolicy Bypass -File scripts\build_desktop.ps1                 instalador + pasta pronta
#   powershell -ExecutionPolicy Bypass -File scripts\build_desktop.ps1 -SomentePasta   so a pasta pronta (mais rapido)
#   powershell -ExecutionPolicy Bypass -File scripts\build_desktop.ps1 -Limpar         refaz o bundle do zero
#
# Etapas: compila o painel, monta desktop\bundle\ (Python, dependencias, ffmpeg, backend e painel),
# instala as dependencias da casca Electron e roda o electron-builder. Saidas em desktop\dist\.
[CmdletBinding()]
param(
    [switch]$SomentePasta,
    [switch]$Limpar
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$frontend = Join-Path $root "frontend"
$desktop = Join-Path $root "desktop"
$dist = Join-Path $desktop "dist"

function Fail([string]$Message) {
    Write-Host ""
    Write-Host "ERRO: $Message" -ForegroundColor Red
    exit 1
}

function Step([string]$Message) {
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}

# npm escreve avisos em stderr; quem decide se deu certo e o codigo de saida.
function Invoke-Npm([string]$Folder, [string[]]$NpmArgs) {
    $saved = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    Push-Location $Folder
    try {
        & npm.cmd @NpmArgs
    } finally {
        Pop-Location
        $ErrorActionPreference = $saved
    }
    if ($LASTEXITCODE -ne 0) {
        Fail "'npm $($NpmArgs -join ' ')' falhou em $Folder (codigo $LASTEXITCODE)."
    }
}

if (-not (Get-Command "npm.cmd" -ErrorAction SilentlyContinue)) {
    Fail "O Node.js nao foi encontrado. Instale o Node.js 22.12 ou mais novo em https://nodejs.org e abra um novo terminal."
}
# O Electron fixado em desktop\package-lock.json (e as ferramentas dele) exige o Node.js 22.12 ou mais novo.
# Conferido aqui para o aviso sair claro e antes das etapas demoradas.
$nodeText = ""
if (Get-Command "node.exe" -ErrorAction SilentlyContinue) { $nodeText = "$(& node.exe --version)".Trim() }
$nodeOk = $false
if ($nodeText -match '^v?(\d+)\.(\d+)\.(\d+)') {
    $nodeOk = [version]"$($Matches[1]).$($Matches[2]).$($Matches[3])" -ge [version]"22.12.0"
}
if (-not $nodeOk) {
    Fail "O Clipador precisa do Node.js 22.12 ou mais novo (instalado: '$nodeText'). Atualize em https://nodejs.org e abra um novo terminal."
}
foreach ($folder in @($frontend, $desktop)) {
    if (-not (Test-Path -LiteralPath (Join-Path $folder "package.json"))) { Fail "Nao encontrei $folder\package.json." }
}

Step "Painel: npm install e npm run build (frontend)"
Invoke-Npm $frontend @("install", "--no-fund", "--no-audit")
Invoke-Npm $frontend @("run", "build")

Step "Bundle: Python, dependencias, ffmpeg, backend e painel (desktop\bundle)"
$prepare = Join-Path $desktop "scripts\prepare-bundle.ps1"
if ($Limpar) { & $prepare -Clean } else { & $prepare }
if ($LASTEXITCODE -ne 0) { Fail "A montagem do bundle falhou (veja a mensagem acima)." }

Step "Casca Electron: npm install (desktop)"
Invoke-Npm $desktop @("install", "--no-fund", "--no-audit")

# Sem certificado de assinatura: o electron-builder nao deve procurar um.
$env:CSC_IDENTITY_AUTO_DISCOVERY = "false"
if ($SomentePasta) {
    Step "electron-builder: pasta pronta (--win dir)"
    Invoke-Npm $desktop @("run", "pack")
} else {
    Step "electron-builder: instalador NSIS (--win nsis)"
    Invoke-Npm $desktop @("run", "dist")
}

$version = (Get-Content -LiteralPath (Join-Path $desktop "package.json") -Raw | ConvertFrom-Json).version
$exe = Join-Path $dist "win-unpacked\Clipador.exe"
$setup = Join-Path $dist "Clipador-Setup-$version.exe"

Write-Host ""
if (-not (Test-Path -LiteralPath $exe)) { Fail "O electron-builder terminou, mas $exe nao existe." }
Write-Host "Pronto." -ForegroundColor Green
Write-Host "  Pasta pronta:  $exe"
if (-not $SomentePasta) {
    if (-not (Test-Path -LiteralPath $setup)) { Fail "O electron-builder terminou, mas o instalador $setup nao existe." }
    $sizeMB = [math]::Round((Get-Item -LiteralPath $setup).Length / 1MB)
    Write-Host "  Instalador:    $setup  ($sizeMB MB)"
}
Write-Host "  Teste rapido:  (Start-Process `"$exe`" --smoke -Wait -PassThru).ExitCode"
Write-Host "                 0 = tudo certo; detalhes em $env:TEMP\clipador-smoke\smoke-result.json"
exit 0
