import json
import os
import shutil
from pathlib import Path
from typing import Any, Dict

# Resolve BASE_DIR: env var BASE_DIR -> parent of app/ -> cwd
_DEFAULT_BASE = Path(__file__).resolve().parent.parent.parent
BASE_DIR = Path(os.environ.get("BASE_DIR", str(_DEFAULT_BASE))).resolve()

BIN_DIR = BASE_DIR / "bin"
TEMP_DIR = BASE_DIR / "temp"
PREFETCH_DIR = TEMP_DIR / "prefetch"
MODELS_DIR = BASE_DIR / "models"
TTS_MODELS_DIR = MODELS_DIR / "tts"
OLLAMA_MODELS_DIR = Path(os.environ.get("OLLAMA_MODELS", str(MODELS_DIR / "ollama")))
WHISPER_MODELS_DIR = MODELS_DIR / "whisper"

LOCAL_VIDS_DIR = BASE_DIR / "Videos_Locais"
DARK_BG_DIR = BASE_DIR / "Fundos_Dark"
DEFAULT_CORTES_DIR = BASE_DIR / "Cortes"
AGENDA_DIR = BASE_DIR / "Agendamentos"
LOGS_DIR = BASE_DIR / "logs"

HISTORICO_FILE = BASE_DIR / "historico.txt"
HISTORICO_JSON = LOGS_DIR / "historico_detalhado.json"
CONTADOR_FILE = BASE_DIR / "contador_videos.txt"
COOKIES_FILE = BASE_DIR / "cookies.txt"
SETTINGS_FILE = BASE_DIR / "settings_mark3.json"
LOCK_FILE = TEMP_DIR / "clipador_mark3.lock"

VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".flv", ".webm", ".ts", ".m4v"}
OLLAMA_URL = os.environ.get("OLLAMA_HOST_URL", "http://127.0.0.1:11434")
GRADIO_HOST = "127.0.0.1"
GRADIO_PORT = int(os.environ.get("CLIPADOR_PORT", "7866"))


def _resolve_exe(local_candidates: list[Path], system_name: str) -> str:
    for cand in local_candidates:
        if cand.exists() and cand.is_file():
            return str(cand)
    found = shutil.which(system_name)
    return found if found else str(local_candidates[0])


FFMPEG_EXE = _resolve_exe([BIN_DIR / "ffmpeg" / "ffmpeg.exe", BIN_DIR / "ffmpeg" / "ffmpeg"], "ffmpeg")
FFPROBE_EXE = _resolve_exe([BIN_DIR / "ffmpeg" / "ffprobe.exe", BIN_DIR / "ffmpeg" / "ffprobe"], "ffprobe")
YTDLP_EXE = _resolve_exe([BIN_DIR / "yt-dlp.exe", BIN_DIR / "yt-dlp"], "yt-dlp")
DENO_EXE = _resolve_exe([BIN_DIR / "deno.exe", BIN_DIR / "deno"], "deno")
OLLAMA_EXE = _resolve_exe([BIN_DIR / "ollama" / "ollama.exe", BIN_DIR / "ollama" / "ollama"], "ollama")


def ensure_directories() -> None:
    for d in (
        BIN_DIR,
        TEMP_DIR,
        PREFETCH_DIR,
        MODELS_DIR,
        TTS_MODELS_DIR,
        OLLAMA_MODELS_DIR,
        WHISPER_MODELS_DIR,
        LOCAL_VIDS_DIR,
        DARK_BG_DIR,
        DEFAULT_CORTES_DIR,
        AGENDA_DIR,
        LOGS_DIR,
    ):
        d.mkdir(parents=True, exist_ok=True)


DEFAULT_SETTINGS: Dict[str, Any] = {
    "text_model": "",
    "vision_model": "",
    "whisper_model": "auto",
    "tts_engine": "local_kokoro",
    "tts_voice": "pf_dora",
    "tts_speed": 1.12,
    "allow_online_tts_fallback": True,
    "auto_confirm_large_downloads": False,
    "language": "pt",
    "max_parallel_jobs": 1,
}


def load_settings() -> Dict[str, Any]:
    ensure_directories()
    data = dict(DEFAULT_SETTINGS)
    if SETTINGS_FILE.exists():
        try:
            loaded = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data.update(loaded)
        except Exception:
            pass
    return data


def save_settings(new_settings: Dict[str, Any]) -> Dict[str, Any]:
    ensure_directories()
    current = load_settings()
    current.update(new_settings)
    SETTINGS_FILE.write_text(json.dumps(current, indent=2, ensure_ascii=False), encoding="utf-8")
    return current
