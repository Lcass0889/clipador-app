# Monta desktop\bundle\ para o empacotamento do app desktop (docs\desktop-contrato.md, secao 2):
#
#   bundle\runtime\python\         CPython 3.12 relocavel (python-build-standalone, via "uv python install")
#                                  + msvcp140.dll e msvcp140_1.dll (Visual C++), copiadas desta maquina
#   bundle\runtime\site-packages\  dependencias Python do backend, sem os pacotes nvidia-*
#   bundle\runtime\ffmpeg\         ffmpeg.exe e ffprobe.exe
#   bundle\app\backend\clipador\   pacote Python do backend
#   bundle\app\backend\assets\     fontes e modelo de rosto
#   bundle\app\frontend\dist\      painel compilado
#
# Uso:
#   powershell -ExecutionPolicy Bypass -File desktop\scripts\prepare-bundle.ps1 [-Clean] [-FfmpegDir C:\ffmpeg\bin]
#
# Pode rodar quantas vezes quiser. O Python e as dependencias (a parte demorada) so sao refeitos quando
# desktop\requirements-runtime.txt muda ou com -Clean; backend, painel, ffmpeg e as bibliotecas do Visual C++
# sao sempre sincronizados.
[CmdletBinding()]
param(
    [switch]$Clean,
    [string]$FfmpegDir = ""
)

$ErrorActionPreference = "Stop"

$desktop = Split-Path -Parent $PSScriptRoot
$root = Split-Path -Parent $desktop
$bundle = Join-Path $desktop "bundle"
$runtime = Join-Path $bundle "runtime"
$appDir = Join-Path $bundle "app"
$pythonDir = Join-Path $runtime "python"
$pythonExe = Join-Path $pythonDir "python.exe"
$sitePackages = Join-Path $runtime "site-packages"
$ffmpegOut = Join-Path $runtime "ffmpeg"
$stampFile = Join-Path $bundle "runtime.stamp"
$reqSource = Join-Path $root "backend\requirements.txt"
$reqFile = Join-Path $desktop "requirements-runtime.txt"
$frontendDist = Join-Path $root "frontend\dist"
$pythonVersion = "3.12"

function Fail([string]$Message) {
    Write-Host ""
    Write-Host "ERRO: $Message" -ForegroundColor Red
    exit 1
}

function Step([string]$Message) {
    Write-Host "==> $Message" -ForegroundColor Cyan
}

# Programas como uv e robocopy escrevem avisos em stderr. Com $ErrorActionPreference = "Stop" e a saida
# redirecionada, o PowerShell 5 trataria a primeira linha como erro fatal; aqui quem decide e o codigo de saida.
function Invoke-Native([scriptblock]$Command) {
    $saved = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Command
    } finally {
        $ErrorActionPreference = $saved
    }
}

# robocopy devolve 0 a 7 quando deu certo (1 = copiou arquivos) e 8 ou mais quando falhou.
function Copy-Tree([string]$From, [string]$To, [string[]]$Options) {
    $roboArgs = @($From, $To, "/NFL", "/NDL", "/NJH", "/NJS", "/NP", "/R:2", "/W:1", "/MT:16") + $Options
    Invoke-Native { & robocopy.exe @roboArgs | Out-Null }
    if ($LASTEXITCODE -ge 8) {
        Fail "Nao foi possivel copiar $From para $To (robocopy devolveu $LASTEXITCODE)."
    }
}

function Remove-PyCache([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return }
    $found = @(Get-ChildItem -LiteralPath $Path -Recurse -Directory -Force -Filter "__pycache__" -ErrorAction SilentlyContinue)
    foreach ($dir in $found) {
        if (Test-Path -LiteralPath $dir.FullName) { Remove-Item -LiteralPath $dir.FullName -Recurse -Force }
    }
}

function Get-SizeMB([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return 0 }
    $sum = (Get-ChildItem -LiteralPath $Path -Recurse -File -Force -ErrorAction SilentlyContinue |
        Measure-Object -Property Length -Sum).Sum
    if (-not $sum) { return 0 }
    return [math]::Round($sum / 1MB)
}

function Get-TextHash([string]$Text) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [System.Text.Encoding]::UTF8.GetBytes($Text)
        return ([System.BitConverter]::ToString($sha.ComputeHash($bytes))).Replace("-", "").ToLower()
    } finally {
        $sha.Dispose()
    }
}

# Roda o Python do bundle com o mesmo arranjo do app (PYTHONPATH = site-packages + app\backend), sem gravar
# __pycache__ no bundle e com os dados numa pasta temporaria. Devolve o codigo de saida.
function Invoke-BundledPython([string[]]$PythonArgs) {
    $scratch = Join-Path $env:TEMP "clipador-bundle-check"
    $saved = @{}
    $temp = @{
        PYTHONPATH              = "$sitePackages;$(Join-Path $appDir 'backend')"
        PYTHONNOUSERSITE        = "1"
        PYTHONDONTWRITEBYTECODE = "1"
        PYTHONUTF8              = "1"
        PYTHONHOME              = $null
        CLIPADOR_DATA_DIR       = $scratch
    }
    foreach ($name in @($temp.Keys)) {
        $saved[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
        [Environment]::SetEnvironmentVariable($name, $temp[$name], "Process")
    }
    try {
        # A saida vai direto para a tela; se entrasse no retorno da funcao, o codigo de saida viria misturado.
        Invoke-Native { & $pythonExe @PythonArgs | Out-Host }
        return $LASTEXITCODE
    } finally {
        foreach ($name in @($saved.Keys)) {
            [Environment]::SetEnvironmentVariable($name, $saved[$name], "Process")
        }
        if (Test-Path -LiteralPath $scratch) {
            Remove-Item -LiteralPath $scratch -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

# Localiza ffmpeg.exe / ffprobe.exe de verdade (segue o atalho simbolico da pasta Links do winget).
function Resolve-Tool([string]$Name) {
    if ($FfmpegDir) {
        $candidate = Join-Path $FfmpegDir "$Name.exe"
        if (-not (Test-Path -LiteralPath $candidate)) { Fail "$Name.exe nao esta em $FfmpegDir (parametro -FfmpegDir)." }
        $item = Get-Item -LiteralPath $candidate
    } else {
        $cmd = Get-Command "$Name.exe" -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $cmd) {
            Fail "$Name nao foi encontrado no PATH. Instale com:  winget install Gyan.FFmpeg  (ou informe -FfmpegDir)."
        }
        $item = Get-Item -LiteralPath $cmd.Source
    }
    if ($item.LinkType -eq "SymbolicLink" -and $item.Target) {
        $target = @($item.Target)[0]
        if (-not [System.IO.Path]::IsPathRooted($target)) { $target = Join-Path $item.DirectoryName $target }
        $item = Get-Item -LiteralPath $target
    }
    return $item
}

# ---------------------------------------------------------------------------- pre-requisitos
Step "Conferindo os pre-requisitos"
if (-not (Get-Command "uv" -ErrorAction SilentlyContinue)) {
    Fail "O uv nao foi encontrado no PATH. Instale com:  winget install astral-sh.uv  e abra um novo terminal."
}
if (-not (Test-Path -LiteralPath $reqSource)) { Fail "Nao encontrei $reqSource." }
if (-not (Test-Path -LiteralPath (Join-Path $root "backend\clipador\main.py"))) {
    Fail "Nao encontrei o backend em $(Join-Path $root 'backend\clipador')."
}
if (-not (Test-Path -LiteralPath (Join-Path $frontendDist "index.html"))) {
    Fail "O painel ainda nao foi compilado ($frontendDist). Rode 'npm install' e 'npm run build' em frontend\, ou use scripts\build_desktop.ps1."
}
$ffmpegExe = Resolve-Tool "ffmpeg"
$ffprobeExe = Resolve-Tool "ffprobe"
$sharedLibs = @(Get-ChildItem -LiteralPath $ffmpegExe.DirectoryName -Filter "avcodec-*.dll" -ErrorAction SilentlyContinue)
if ($ffmpegExe.Length -lt 5MB -and $sharedLibs.Count -eq 0) {
    Fail "O ffmpeg em $($ffmpegExe.FullName) parece ser so um atalho. Informe a pasta do executavel de verdade com -FfmpegDir."
}

if ($Clean -and (Test-Path -LiteralPath $bundle)) {
    Step "Apagando o bundle anterior (-Clean)"
    Remove-Item -LiteralPath $bundle -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $runtime, $appDir | Out-Null

# ---------------------------------------------------------------------------- requisitos do runtime
# Tudo de backend\requirements.txt menos os pacotes nvidia-* (instalados depois pelo proprio app, em
# CLIPADOR_GPU_DIR) e as dependencias de teste.
$reqLines = @()
foreach ($line in (Get-Content -LiteralPath $reqSource -Encoding UTF8)) {
    $text = $line.Trim()
    if ($text -eq "" -or $text.StartsWith("#")) { continue }
    if ($text -match '^(nvidia-|pytest([^a-z0-9_-]|$)|respx([^a-z0-9_-]|$))') { continue }
    $reqLines += $text
}
if ($reqLines.Count -eq 0) { Fail "Nenhuma dependencia encontrada em $reqSource." }
$reqHeader = @(
    "# Dependencias Python que vao dentro do app desktop.",
    "# Gerado por desktop\scripts\prepare-bundle.ps1 a partir de backend\requirements.txt",
    "# (sem os pacotes nvidia-* e sem as dependencias de teste). Nao edite a mao."
)
[System.IO.File]::WriteAllLines($reqFile, [string[]]($reqHeader + $reqLines), (New-Object System.Text.UTF8Encoding($false)))
$stamp = Get-TextHash (($reqLines -join "`n") + "|python=$pythonVersion|layout=1")

# ---------------------------------------------------------------------------- Python relocavel
if (-not (Test-Path -LiteralPath $pythonExe)) {
    Step "Baixando o Python $pythonVersion relocavel (uv python install)"
    $uvHome = Join-Path $env:TEMP "clipador-uv-python"
    $previous = $env:UV_PYTHON_INSTALL_DIR
    $env:UV_PYTHON_INSTALL_DIR = $uvHome
    try {
        # --no-bin / --no-registry: nada de atalhos no perfil nem de registro no Windows; e so uma copia de trabalho.
        Invoke-Native { & uv python install $pythonVersion --no-bin --no-registry }
        if ($LASTEXITCODE -ne 0) {
            Invoke-Native { & uv python install $pythonVersion }   # versoes antigas do uv nao conhecem essas opcoes
        }
        if ($LASTEXITCODE -ne 0) {
            Fail "O uv nao conseguiu instalar o Python $pythonVersion (codigo $LASTEXITCODE). Confira a conexao com a internet."
        }
    } finally {
        if ($null -eq $previous) {
            Remove-Item Env:\UV_PYTHON_INSTALL_DIR -ErrorAction SilentlyContinue
        } else {
            $env:UV_PYTHON_INSTALL_DIR = $previous
        }
    }
    # A pasta de verdade tem a versao completa no nome (cpython-3.12.x-windows-x86_64-none).
    # A entrada sem o numero final (cpython-3.12-windows-x86_64-none) e uma juncao e nao serve para copiar.
    $namePattern = '^cpython-' + [regex]::Escape($pythonVersion) + '\.(\d+)-windows-x86_64-none$'
    $source = Get-ChildItem -LiteralPath $uvHome -Directory |
        Where-Object { $_.Name -match $namePattern -and -not ($_.Attributes -band [System.IO.FileAttributes]::ReparsePoint) } |
        Sort-Object { [int]([regex]::Match($_.Name, $namePattern).Groups[1].Value) } |
        Select-Object -Last 1
    if (-not $source -or -not (Test-Path -LiteralPath (Join-Path $source.FullName "python.exe"))) {
        Fail "Nao encontrei a pasta cpython-$pythonVersion.x-windows-x86_64-none em $uvHome."
    }

    Step "Copiando $($source.Name) para o bundle"
    if (Test-Path -LiteralPath $pythonDir) { Remove-Item -LiteralPath $pythonDir -Recurse -Force }
    Copy-Tree $source.FullName $pythonDir @("/E", "/XD", "__pycache__")
    # O app nao usa Tk, IDLE nem a suite de testes da biblioteca padrao. O pip fica: instala o pacote de GPU.
    foreach ($relative in @("tcl", "Lib\test", "Lib\idlelib", "Lib\tkinter")) {
        $target = Join-Path $pythonDir $relative
        if (Test-Path -LiteralPath $target) { Remove-Item -LiteralPath $target -Recurse -Force }
    }
    Remove-PyCache $pythonDir
    if (-not (Test-Path -LiteralPath $pythonExe)) { Fail "A copia do Python nao gerou $pythonExe." }
    if (-not (Test-Path -LiteralPath (Join-Path $pythonDir "Lib\site-packages\pip"))) {
        Fail "O Python copiado veio sem o pip, que o app usa para instalar a aceleracao NVIDIA."
    }
    # Python novo: as dependencias sao reinstaladas para ele.
    if (Test-Path -LiteralPath $stampFile) { Remove-Item -LiteralPath $stampFile -Force }
} else {
    Write-Host "    Python ja esta no bundle." -ForegroundColor DarkGray
}

# ---------------------------------------------------------------------------- bibliotecas do Visual C++
# O ctranslate2 (transcricao) e o onnxruntime (filtro de fala) dependem de msvcp140.dll e msvcp140_1.dll.
# Elas nao vem com o Windows nem com o Python relocavel (que so traz vcruntime140*.dll): sao do Visual C++
# Redistributable. Ao lado do python.exe o Windows as encontra antes de procurar em System32, entao a
# transcricao funciona tambem no computador que nao tem esse pacote instalado.
# Fica fora do bloco acima e roda sempre: um bundle ja montado tambem recebe os arquivos, e sempre na versao
# desta maquina (a copia do bundle tem preferencia sobre a do Windows, entao nao pode ficar velha).
Step "Copiando as bibliotecas do Visual C++ (msvcp140)"
$vcDlls = @("msvcp140.dll", "msvcp140_1.dll")
# Num PowerShell de 32 bits, "System32" leva a pasta das DLLs de 32 bits; a de 64 bits atende por "Sysnative".
$systemDir = Join-Path $env:SystemRoot "System32"
if (-not [Environment]::Is64BitProcess) { $systemDir = Join-Path $env:SystemRoot "Sysnative" }
# A copia do bundle passa a valer para todos os usuarios, inclusive os que tem um Redistributable mais novo
# instalado. Com uma msvcp140 antiga ao lado do python.exe (visto com a 14.36), importar o onnxruntime derruba
# o Python sem mensagem nenhuma. A referencia de "antiga" e o vcruntime140.dll que ja acompanha o Python do
# bundle: se o pacote desta maquina for de uma versao anterior a dele, para aqui, dizendo o motivo.
$vcMin = $null
$vcRuntime = Join-Path $pythonDir "vcruntime140.dll"
if (Test-Path -LiteralPath $vcRuntime) {
    $vcInfo = (Get-Item -LiteralPath $vcRuntime).VersionInfo
    $vcMin = [version]"$($vcInfo.FileMajorPart).$($vcInfo.FileMinorPart)"
}
foreach ($name in $vcDlls) {
    $source = Join-Path $systemDir $name
    if (-not (Test-Path -LiteralPath $source)) {
        Fail "Nao encontrei $name em $systemDir. Instale o Microsoft Visual C++ Redistributable (x64) nesta maquina com:  winget install Microsoft.VCRedist.2015+.x64"
    }
    $vcInfo = (Get-Item -LiteralPath $source).VersionInfo
    $vcFound = [version]"$($vcInfo.FileMajorPart).$($vcInfo.FileMinorPart)"
    if ($vcMin -and $vcFound -lt $vcMin) {
        Fail "O Microsoft Visual C++ Redistributable (x64) desta maquina esta desatualizado: $name e da versao $vcFound e o programa precisa da $vcMin ou mais nova. Atualize com:  winget upgrade Microsoft.VCRedist.2015+.x64"
    }
    Copy-Item -LiteralPath $source -Destination (Join-Path $pythonDir $name) -Force
}

# ---------------------------------------------------------------------------- dependencias
$oldStamp = ""
if (Test-Path -LiteralPath $stampFile) { $oldStamp = (Get-Content -LiteralPath $stampFile -Raw).Trim() }
$complete = (Test-Path -LiteralPath (Join-Path $sitePackages "fastapi")) -and (Test-Path -LiteralPath (Join-Path $sitePackages "uvicorn"))
if ($oldStamp -ne $stamp -or -not $complete) {
    Step "Instalando as dependencias Python em runtime\site-packages (pode levar alguns minutos)"
    if (Test-Path -LiteralPath $stampFile) { Remove-Item -LiteralPath $stampFile -Force }
    if (Test-Path -LiteralPath $sitePackages) { Remove-Item -LiteralPath $sitePackages -Recurse -Force }
    Invoke-Native { & uv pip install --python $pythonExe --target $sitePackages --link-mode copy -r $reqFile }
    if ($LASTEXITCODE -ne 0) {
        Fail "A instalacao das dependencias falhou (uv pip install devolveu $LASTEXITCODE)."
    }
    # Os executaveis de console (uvicorn.exe etc.) apontam para caminhos desta maquina e o app nao os usa.
    $scripts = Join-Path $sitePackages "bin"
    if (Test-Path -LiteralPath $scripts) { Remove-Item -LiteralPath $scripts -Recurse -Force }
    Remove-PyCache $sitePackages
    [System.IO.File]::WriteAllText($stampFile, $stamp)
} else {
    Write-Host "    Dependencias Python ja estao em dia." -ForegroundColor DarkGray
}

# ---------------------------------------------------------------------------- ffmpeg
Step "Copiando ffmpeg e ffprobe"
New-Item -ItemType Directory -Force -Path $ffmpegOut | Out-Null
$toCopy = @($ffmpegExe, $ffprobeExe)
if ($sharedLibs.Count -gt 0) {
    # Build "shared": os executaveis dependem das DLLs que ficam ao lado.
    $toCopy += @(Get-ChildItem -LiteralPath $ffmpegExe.DirectoryName -Filter "*.dll")
}
foreach ($file in $toCopy) {
    $dest = Join-Path $ffmpegOut $file.Name
    $same = $false
    if (Test-Path -LiteralPath $dest) {
        $existing = Get-Item -LiteralPath $dest
        $same = ($existing.Length -eq $file.Length) -and ($existing.LastWriteTimeUtc -eq $file.LastWriteTimeUtc)
    }
    if (-not $same) { Copy-Item -LiteralPath $file.FullName -Destination $dest -Force }
}
Invoke-Native { & (Join-Path $ffmpegOut "ffmpeg.exe") -hide_banner -version | Out-Null }
if ($LASTEXITCODE -ne 0) { Fail "O ffmpeg copiado para $ffmpegOut nao executa." }

# ---------------------------------------------------------------------------- backend e painel
Step "Sincronizando o backend e o painel"
Copy-Tree (Join-Path $root "backend\clipador") (Join-Path $appDir "backend\clipador") @("/MIR", "/XD", "__pycache__", "/XF", "*.pyc")
Copy-Tree (Join-Path $root "backend\assets") (Join-Path $appDir "backend\assets") @("/MIR")
Copy-Tree $frontendDist (Join-Path $appDir "frontend\dist") @("/MIR")

# ---------------------------------------------------------------------------- conferencia
Step "Conferindo o bundle"
$expected = @(
    $pythonExe,
    (Join-Path $pythonDir "Lib\site-packages\pip"),
    (Join-Path $sitePackages "fastapi"),
    (Join-Path $ffmpegOut "ffmpeg.exe"),
    (Join-Path $ffmpegOut "ffprobe.exe"),
    (Join-Path $appDir "backend\clipador\main.py"),
    (Join-Path $appDir "backend\assets"),
    (Join-Path $appDir "frontend\dist\index.html")
)
foreach ($name in $vcDlls) { $expected += (Join-Path $pythonDir $name) }
foreach ($path in $expected) {
    if (-not (Test-Path -LiteralPath $path)) { Fail "Faltou no bundle: $path" }
}
# Importar nao basta para conferir as bibliotecas do Visual C++: esta maquina tem o Redistributable, entao a
# importacao daria certo mesmo sem as copias do bundle. O que prova que o programa nao depende do pacote e o
# Windows ter carregado msvcp140*.dll da pasta do python.exe. O onnxruntime entra aqui porque o backend so
# o importa na hora de transcrever. (Sem aspas duplas no codigo: o PowerShell 5 as perde ao passar o argumento.)
$checkCode = @'
import fastapi, uvicorn, sqlalchemy, cv2, PIL, faster_whisper, onnxruntime, anthropic
import clipador.main
import ctypes, os, sys
kernel32 = ctypes.WinDLL('kernel32')
kernel32.GetModuleHandleW.restype = ctypes.c_void_p
kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
kernel32.GetModuleFileNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint]
home = os.path.dirname(os.path.realpath(sys.executable))
wrong = []
for name in sys.argv[1:]:
    handle = kernel32.GetModuleHandleW(name)
    loaded = ctypes.create_unicode_buffer(32768)
    if handle:
        kernel32.GetModuleFileNameW(handle, loaded, len(loaded))
    folder = os.path.dirname(os.path.realpath(loaded.value)) if loaded.value else ''
    if os.path.normcase(folder) != os.path.normcase(home):
        wrong.append(name + ' veio de ' + (loaded.value or '(nao foi carregada)'))
if wrong:
    print('    ERRO: ' + '; '.join(wrong) + '. Esperado: ' + home)
    sys.exit(3)
print('    backend importado com o Python do bundle; msvcp140 carregada do proprio bundle')
'@
$code = Invoke-BundledPython (@("-c", ($checkCode -replace "`r", "")) + $vcDlls)
if ($code -eq 3) {
    Fail "O Python do bundle nao usou as copias de msvcp140 que estao em $pythonDir (veja a linha acima). Assim a transcricao falharia nos computadores sem o Visual C++ Redistributable."
}
if ($code -ne 0) {
    Fail "O backend nao importou com o Python do bundle (veja o erro acima). Rode de novo com -Clean se as dependencias mudaram."
}
Remove-PyCache $bundle

Write-Host ""
Write-Host ("  runtime\python         {0,6} MB" -f (Get-SizeMB $pythonDir))
Write-Host ("  runtime\site-packages  {0,6} MB" -f (Get-SizeMB $sitePackages))
Write-Host ("  runtime\ffmpeg         {0,6} MB" -f (Get-SizeMB $ffmpegOut))
Write-Host ("  app                    {0,6} MB" -f (Get-SizeMB $appDir))
Write-Host ""
Write-Host "Bundle pronto em $bundle" -ForegroundColor Green
exit 0
