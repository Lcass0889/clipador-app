@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul
color 0B

:: ============================================================================
:: CLIPADOR PRO MARK 3.0 — ULTIMATE PRODUCTION EDITION [INSTALADOR]
:: Compativel com Windows 10 e Windows 11 (x64)
:: ============================================================================

set "BASE_DIR=%~dp0"
if "%BASE_DIR:~-1%"=="\" set "BASE_DIR=%BASE_DIR:~0,-1%"

set "APP_DIR=%BASE_DIR%\app"
set "BIN_DIR=%BASE_DIR%\bin"
set "TEMP_DIR=%BASE_DIR%\temp"
set "MODELS_DIR=%BASE_DIR%\models"
set "OLLAMA_MODELS_DIR=%MODELS_DIR%\ollama"
set "TTS_MODELS_DIR=%MODELS_DIR%\tts"
set "WHISPER_MODELS_DIR=%MODELS_DIR%\whisper"
set "LOCAL_VIDS=%BASE_DIR%\Videos_Locais"
set "DARK_BG_DIR=%BASE_DIR%\Fundos_Dark"
set "CORTES_DIR=%BASE_DIR%\Cortes"
set "AGENDA_DIR=%BASE_DIR%\Agendamentos"
set "LOGS_DIR=%BASE_DIR%\logs"

set "VENV_DIR=%BIN_DIR%\venv"
set "PY_PORTABLE=%BIN_DIR%\python"
set "FFMPEG_DIR=%BIN_DIR%\ffmpeg"
set "OLLAMA_DIR=%BIN_DIR%\ollama"

:: Isolamento de caches dentro da pasta do projeto (sem apagar dados do usuario)
set "TEMP=%TEMP_DIR%"
set "TMP=%TEMP_DIR%"
set "PIP_CACHE_DIR=%TEMP_DIR%\pip_cache"
set "HF_HOME=%TEMP_DIR%\hf_cache"
set "TORCH_HOME=%TEMP_DIR%\torch_cache"
set "OLLAMA_MODELS=%OLLAMA_MODELS_DIR%"
set "OLLAMA_HOST=127.0.0.1:11434"
set "PATH=%VENV_DIR%\Scripts;%PY_PORTABLE%;%PY_PORTABLE%\Scripts;%FFMPEG_DIR%;%OLLAMA_DIR%;%BIN_DIR%;%PATH%"

for %%D in ("%APP_DIR%" "%BIN_DIR%" "%TEMP_DIR%" "%MODELS_DIR%" "%OLLAMA_MODELS_DIR%" "%TTS_MODELS_DIR%" "%WHISPER_MODELS_DIR%" "%LOCAL_VIDS%" "%DARK_BG_DIR%" "%CORTES_DIR%" "%AGENDA_DIR%" "%LOGS_DIR%" "%PIP_CACHE_DIR%" "%HF_HOME%") do (
    if not exist "%%~D" mkdir "%%~D"
)

title Instalador — Clipador Pro Mark 3.0
cls
echo ============================================================================
echo    CLIPADOR PRO MARK 3.0 — ULTIMATE PRODUCTION EDITION [INSTALADOR]
echo    Pasta do Projeto: %BASE_DIR%
echo ============================================================================
echo.

if not exist "%APP_DIR%\main.py" (
    echo [ERRO] Pasta "app\main.py" nao encontrada em %BASE_DIR%.
    echo Certifique-se de extrair todos os arquivos do Clipador Pro Mark 3.0 juntos.
    pause
    exit /b 1
)

:: ============================================================================
:: PASSO 1/6: PYTHON ISOLADO (3.10 - 3.12 ou Portatil 3.11.9)
:: ============================================================================
set "ACTIVE_PY="
if exist "%VENV_DIR%\Scripts\python.exe" (
    "%VENV_DIR%\Scripts\python.exe" -c "import sys; assert (3,10) <= sys.version_info[:2] <= (3,12)" >nul 2>&1
    if !errorlevel! equ 0 (
        set "ACTIVE_PY=%VENV_DIR%\Scripts\python.exe"
        echo [OK] Passo 1/6: Ambiente virtual Python verificado.
        goto :STEP_FFMPEG
    )
)
if exist "%PY_PORTABLE%\python.exe" (
    "%PY_PORTABLE%\python.exe" -c "import sys; assert sys.version_info[:2] >= (3,10)" >nul 2>&1
    if !errorlevel! equ 0 (
        set "ACTIVE_PY=%PY_PORTABLE%\python.exe"
        echo [OK] Passo 1/6: Python portatil verificado.
        goto :STEP_FFMPEG
    )
)

echo [..] Passo 1/6: Configurando Python 3.10-3.12 isolado...
set "SYS_PY="
where python >nul 2>&1
if !errorlevel! equ 0 (
    for /f "delims=" %%P in ('where python') do (
        echo "%%P" | findstr /I "WindowsApps" >nul
        if errorlevel 1 (
            "%%P" -c "import sys; assert (3,10) <= sys.version_info[:2] <= (3,12)" >nul 2>&1
            if !errorlevel! equ 0 (
                if not defined SYS_PY set "SYS_PY=%%P"
            )
        )
    )
)
if defined SYS_PY (
    "!SYS_PY!" -m venv "%VENV_DIR%"
    if exist "%VENV_DIR%\Scripts\python.exe" (
        set "ACTIVE_PY=%VENV_DIR%\Scripts\python.exe"
        echo [OK] Passo 1/6: Ambiente virtual criado com !SYS_PY!.
        goto :STEP_FFMPEG
    )
)

echo [..] Baixando Python 3.11.9 portatil oficial (HTTPS verificado)...
mkdir "%PY_PORTABLE%" 2>nul
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -Uri 'https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip' -OutFile '%TEMP_DIR%\python.zip'; if ((Get-Item '%TEMP_DIR%\python.zip').Length -lt 5000000) { throw 'Download Python incompleto' }; Expand-Archive -Path '%TEMP_DIR%\python.zip' -DestinationPath '%PY_PORTABLE%' -Force"
if errorlevel 1 (
    echo [ERRO] Falha ao baixar ou extrair Python 3.11.9 portatil.
    pause
    exit /b 1
)
del /q "%TEMP_DIR%\python.zip" 2>nul
powershell -NoProfile -ExecutionPolicy Bypass -Command "$pth = Get-ChildItem '%PY_PORTABLE%\python*._pth' | Select-Object -First 1; (Get-Content $pth.FullName) -replace '#import site', 'import site' | Set-Content $pth.FullName"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -Uri 'https://bootstrap.pypa.io/get-pip.py' -OutFile '%TEMP_DIR%\get-pip.py'"
if errorlevel 1 (
    echo [ERRO] Falha ao baixar get-pip.py.
    pause
    exit /b 1
)
"%PY_PORTABLE%\python.exe" "%TEMP_DIR%\get-pip.py" --no-warn-script-location
if errorlevel 1 (
    echo [ERRO] Falha ao instalar pip no Python portatil.
    pause
    exit /b 1
)
del /q "%TEMP_DIR%\get-pip.py" 2>nul
set "ACTIVE_PY=%PY_PORTABLE%\python.exe"
echo [OK] Passo 1/6: Python portatil instalado e validado.

:: ============================================================================
:: PASSO 2/6: FFMPEG & FFPROBE (COM VALIDACAO DE BINARIO)
:: ============================================================================
:STEP_FFMPEG
"%FFMPEG_DIR%\ffmpeg.exe" -version >nul 2>&1
if !errorlevel! equ 0 (
    "%FFMPEG_DIR%\ffprobe.exe" -version >nul 2>&1
    if !errorlevel! equ 0 (
        echo [OK] Passo 2/6: FFmpeg e FFprobe validados.
        goto :STEP_YTDLP
    )
)
echo [..] Passo 2/6: Baixando FFmpeg + FFprobe (GPL Win64)...
mkdir "%FFMPEG_DIR%" 2>nul
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -Uri 'https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip' -OutFile '%TEMP_DIR%\ffmpeg.zip'; if ((Get-Item '%TEMP_DIR%\ffmpeg.zip').Length -lt 20000000) { throw 'Download FFmpeg incompleto' }; Expand-Archive -Path '%TEMP_DIR%\ffmpeg.zip' -DestinationPath '%TEMP_DIR%\ff_ext' -Force; Get-ChildItem '%TEMP_DIR%\ff_ext' -Recurse -Filter '*.exe' | Copy-Item -Destination '%FFMPEG_DIR%' -Force"
if errorlevel 1 (
    echo [ERRO] Falha ao baixar/extrair FFmpeg.
    pause
    exit /b 1
)
rmdir /s /q "%TEMP_DIR%\ff_ext" 2>nul
del /q "%TEMP_DIR%\ffmpeg.zip" 2>nul
"%FFMPEG_DIR%\ffmpeg.exe" -version >nul 2>&1
if errorlevel 1 (
    echo [ERRO] FFmpeg extraido falhou na verificacao de execucao.
    pause
    exit /b 1
)
echo [OK] Passo 2/6: FFmpeg e FFprobe prontos.

:: ============================================================================
:: PASSO 3/6: YT-DLP (COM ATUALIZACAO SEGURA)
:: ============================================================================
:STEP_YTDLP
if not exist "%BIN_DIR%\yt-dlp.exe" (
    echo [..] Passo 3/6: Baixando yt-dlp oficial...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -Uri 'https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe' -OutFile '%BIN_DIR%\yt-dlp.exe'; if ((Get-Item '%BIN_DIR%\yt-dlp.exe').Length -lt 5000000) { throw 'Download yt-dlp incompleto' }"
    if errorlevel 1 (
        echo [ERRO] Falha ao baixar yt-dlp.exe.
        pause
        exit /b 1
    )
) else (
    echo [..] Atualizando yt-dlp...
    "%BIN_DIR%\yt-dlp.exe" -U >nul 2>&1
)
"%BIN_DIR%\yt-dlp.exe" --version >nul 2>&1
if errorlevel 1 (
    echo [ERRO] yt-dlp.exe corrompido ou invalido. Apague bin\yt-dlp.exe e tente novamente.
    pause
    exit /b 1
)
echo [OK] Passo 3/6: yt-dlp pronto.

:: ============================================================================
:: PASSO 4/6: DENO JS RUNTIME
:: ============================================================================
if not exist "%BIN_DIR%\deno.exe" (
    echo [..] Passo 4/6: Baixando motor JS Deno...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -Uri 'https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip' -OutFile '%TEMP_DIR%\deno.zip'; if ((Get-Item '%TEMP_DIR%\deno.zip').Length -lt 10000000) { throw 'Download Deno incompleto' }; Expand-Archive -Path '%TEMP_DIR%\deno.zip' -DestinationPath '%BIN_DIR%' -Force"
    if errorlevel 1 (
        echo [ERRO] Falha ao baixar/extrair Deno.
        pause
        exit /b 1
    )
    del /q "%TEMP_DIR%\deno.zip" 2>nul
)
"%BIN_DIR%\deno.exe" --version >nul 2>&1
if errorlevel 1 (
    echo [ERRO] deno.exe falhou na verificacao.
    pause
    exit /b 1
)
echo [OK] Passo 4/6: Deno pronto.

:: ============================================================================
:: PASSO 5/6: OLLAMA LOCAL
:: ============================================================================
if not exist "%OLLAMA_DIR%\ollama.exe" (
    echo [..] Passo 5/6: Baixando motor de IA local Ollama...
    mkdir "%OLLAMA_DIR%" 2>nul
    powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -Uri 'https://github.com/ollama/ollama/releases/latest/download/ollama-windows-amd64.zip' -OutFile '%TEMP_DIR%\ollama.zip'; if ((Get-Item '%TEMP_DIR%\ollama.zip').Length -lt 50000000) { throw 'Download Ollama incompleto' }; Expand-Archive -Path '%TEMP_DIR%\ollama.zip' -DestinationPath '%OLLAMA_DIR%' -Force"
    if errorlevel 1 (
        echo [ERRO] Falha ao baixar/extrair Ollama.
        pause
        exit /b 1
    )
    del /q "%TEMP_DIR%\ollama.zip" 2>nul
)
"%OLLAMA_DIR%\ollama.exe" --version >nul 2>&1
if errorlevel 1 (
    echo [ERRO] ollama.exe falhou na verificacao.
    pause
    exit /b 1
)
echo [OK] Passo 5/6: Ollama pronto.

:: ============================================================================
:: PASSO 6/6: DEPENDENCIAS PYTHON (VERIFICACAO REAL DE IMPORTS)
:: ============================================================================
echo [..] Passo 6/6: Verificando pacotes Python necessarios...
"%ACTIVE_PY%" -c "import gradio, faster_whisper, cv2, numpy, scipy, requests, PIL, psutil, kokoro_onnx, piper, edge_tts" >nul 2>&1
if !errorlevel! neq 0 (
    echo [..] Instalando/atualizando dependencias via requirements.txt...
    "%ACTIVE_PY%" -m pip install --upgrade pip --no-warn-script-location
    "%ACTIVE_PY%" -m pip install -r "%BASE_DIR%\requirements.txt" --no-warn-script-location
    if errorlevel 1 (
        echo [ERRO] Falha ao instalar dependencias Python. Verifique sua conexao e tente novamente.
        pause
        exit /b 1
    )
    "%ACTIVE_PY%" -c "import gradio, faster_whisper, cv2, numpy, scipy, requests, PIL, psutil, kokoro_onnx, piper, edge_tts" >nul 2>&1
    if errorlevel 1 (
        echo [ERRO] Alguns modulos ainda falharam ao importar apos a instalacao.
        pause
        exit /b 1
    )
)
echo [OK] Passo 6/6: Todos os modulos Python validados com sucesso!
echo.

:: ============================================================================
:: DETECCAO DE HARDWARE E OFERTA INTERATIVA DE MODELOS OLLAMA
:: ============================================================================
tasklist /FI "IMAGENAME eq ollama.exe" 2>NUL | find /I /N "ollama.exe" >NUL
if not "%ERRORLEVEL%"=="0" (
    powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%OLLAMA_DIR%\ollama.exe' -ArgumentList 'serve' -WindowStyle Hidden"
    timeout /t 4 /nobreak >nul
)

for /f "tokens=1,2,3 delims=|" %%A in ('"%ACTIVE_PY%" -c "import sys; sys.path.insert(0, r'%BASE_DIR%'); from app.core.hardware import detect_hardware; h=detect_hardware(); print(f'{h.recommended_text_model}|{h.recommended_vision_model}|{h.disk_free_gb:.1f}')"') do (
    set "REC_TEXT=%%A"
    set "REC_VIS=%%B"
    set "DISK_FREE=%%C"
)

echo [HARDWARE] Espaco livre em disco: %DISK_FREE% GB
echo [HARDWARE] Modelos recomendados: Texto=%REC_TEXT% ^| Visao=%REC_VIS%
echo.
set /p PULL_ASK="Deseja baixar os modelos recomendados agora? (pode consumir 3 a 16 GB) [S/N]: "
if /I "%PULL_ASK%"=="S" (
    "%OLLAMA_DIR%\ollama.exe" list | findstr /I "%REC_TEXT%" >nul
    if errorlevel 1 (
        echo [IA] Baixando modelo de texto %REC_TEXT%...
        "%OLLAMA_DIR%\ollama.exe" pull %REC_TEXT%
    )
    "%OLLAMA_DIR%\ollama.exe" list | findstr /I "%REC_VIS%" >nul
    if errorlevel 1 (
        echo [IA] Baixando modelo de visao %REC_VIS%...
        "%OLLAMA_DIR%\ollama.exe" pull %REC_VIS%
    )
) else (
    echo [INFO] Download de modelos adiado. Voce pode baixar depois na Aba 4 da interface!
)

powershell -NoProfile -ExecutionPolicy Bypass -Command "$ws = New-Object -ComObject WScript.Shell; $s = $ws.CreateShortcut([Environment]::GetFolderPath('Desktop') + '\Clipador Pro Mark 3.lnk'); $s.TargetPath = '%BASE_DIR%\iniciar.bat'; $s.WorkingDirectory = '%BASE_DIR%'; $s.Save()" >nul 2>&1

echo.
echo ============================================================================
echo    INSTALACAO CONCLUIDA! Use "iniciar.bat" ou o atalho na Area de Trabalho.
echo ============================================================================
pause
exit /b 0
