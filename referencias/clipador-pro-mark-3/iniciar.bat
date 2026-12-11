@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul
color 0B

:: ============================================================================
:: CLIPADOR PRO MARK 3.0 — ULTIMATE PRODUCTION EDITION [INICIALIZADOR]
:: ============================================================================

set "BASE_DIR=%~dp0"
if "%BASE_DIR:~-1%"=="\" set "BASE_DIR=%BASE_DIR:~0,-1%"

set "BIN_DIR=%BASE_DIR%\bin"
set "TEMP_DIR=%BASE_DIR%\temp"
set "MODELS_DIR=%BASE_DIR%\models"
set "VENV_DIR=%BIN_DIR%\venv"
set "PY_PORTABLE=%BIN_DIR%\python"
set "FFMPEG_DIR=%BIN_DIR%\ffmpeg"
set "OLLAMA_DIR=%BIN_DIR%\ollama"

set "TEMP=%TEMP_DIR%"
set "TMP=%TEMP_DIR%"
set "PIP_CACHE_DIR=%TEMP_DIR%\pip_cache"
set "HF_HOME=%TEMP_DIR%\hf_cache"
set "TORCH_HOME=%TEMP_DIR%\torch_cache"
set "HF_HUB_DISABLE_SYMLINKS_WARNING=1"
set "HF_HUB_VERBOSITY=error"
set "OLLAMA_MODELS=%MODELS_DIR%\ollama"
set "OLLAMA_HOST=127.0.0.1:11434"
set "PATH=%VENV_DIR%\Scripts;%PY_PORTABLE%;%PY_PORTABLE%\Scripts;%FFMPEG_DIR%;%OLLAMA_DIR%;%BIN_DIR%;%PATH%"

title Clipador Pro Mark 3.0 — Ultimate Production Edition

netstat -ano | findstr ":7866" | findstr "LISTENING" >nul
if "%ERRORLEVEL%"=="0" (
    echo [!] O Clipador Pro Mark 3.0 ja esta em execucao! Abrindo navegador...
    start http://127.0.0.1:7866
    timeout /t 3 >nul
    exit /b 0
)

set "ACTIVE_PY="
if exist "%VENV_DIR%\Scripts\python.exe" set "ACTIVE_PY=%VENV_DIR%\Scripts\python.exe"
if not defined ACTIVE_PY if exist "%PY_PORTABLE%\python.exe" set "ACTIVE_PY=%PY_PORTABLE%\python.exe"

if not defined ACTIVE_PY (
    echo [!] Ambiente Python nao encontrado. Executando instalar.bat...
    call "%BASE_DIR%\instalar.bat"
    exit /b !errorlevel!
)

"%ACTIVE_PY%" -c "import gradio, faster_whisper, cv2, kokoro_onnx, piper" >nul 2>&1
if errorlevel 1 (
    echo [ERRO] Dependencias incompletas detectadas. Execute instalar.bat para reparar.
    pause
    exit /b 1
)

if exist "%OLLAMA_DIR%\ollama.exe" (
    tasklist /FI "IMAGENAME eq ollama.exe" 2>NUL | find /I /N "ollama.exe" >NUL
    if not "%ERRORLEVEL%"=="0" (
        echo [..] Iniciando motor de IA Ollama em segundo plano...
        powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%OLLAMA_DIR%\ollama.exe' -ArgumentList 'serve' -WindowStyle Hidden"
        timeout /t 4 /nobreak >nul
    )
)

echo ============================================================================
echo    INICIANDO CLIPADOR PRO MARK 3.0 EM http://127.0.0.1:7866
echo    NAO feche esta janela enquanto estiver produzindo videos!
echo ============================================================================
echo.

start "" cmd /c "timeout /t 4 /nobreak >nul & start http://127.0.0.1:7866"
"%ACTIVE_PY%" "%BASE_DIR%\app\main.py"

echo.
echo Clipador Pro Mark 3.0 encerrado.
pause
exit /b 0
