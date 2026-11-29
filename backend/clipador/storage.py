"""Arquivos em disco: validacao, limites, limpeza e exclusao."""

from __future__ import annotations

import hashlib
import shutil
import time
from pathlib import Path

from .config import get_settings
from .jobs.queue import PermanentError
from .media.ffmpeg import FFmpegError, MediaInfo, probe

ALLOWED_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".flv", ".ts"}
ALLOWED_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}
ALLOWED_AUDIO_EXT = {".mp3", ".wav", ".m4a", ".ogg", ".flac"}


def video_dir(video_id: int) -> Path:
    d = get_settings().videos_dir / str(video_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def clip_dir(clip_id: int) -> Path:
    d = get_settings().clips_dir / str(clip_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def safe_name(name: str) -> str:
    keep = "".join(c if c.isalnum() or c in "-_. " else "_" for c in Path(name).name)
    return keep.strip(" .")[:120] or "arquivo"


def sha256_file(path: Path, chunk: int = 4 * 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while data := f.read(chunk):
            h.update(data)
    return h.hexdigest()


def dir_size(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def storage_usage() -> dict:
    s = get_settings()
    videos, clips, tmp = dir_size(s.videos_dir), dir_size(s.clips_dir), dir_size(s.temp_dir)
    # gravacao bruta das lives e pacotes de publicacao manual tambem ocupam o disco do Clipador
    lives, exports = dir_size(s.data_dir / "lives"), dir_size(s.data_dir / "exports")
    models = dir_size(s.data_dir / "models")
    free = shutil.disk_usage(s.data_dir).free
    used = videos + clips + tmp + lives + exports
    return {"videos_bytes": videos, "clips_bytes": clips, "temp_bytes": tmp, "lives_bytes": lives,
            "exports_bytes": exports, "models_bytes": models, "used_bytes": used,
            "limit_bytes": int(s.storage_limit_gb * 1024 ** 3), "disk_free_bytes": free}


def check_storage(incoming_bytes: int = 0) -> None:
    usage = storage_usage()
    if usage["used_bytes"] + incoming_bytes > usage["limit_bytes"]:
        raise PermanentError(
            "Limite de armazenamento do Clipador atingido. Exclua vídeos ou cortes antigos, ou aumente "
            "CLIPADOR_STORAGE_LIMIT_GB.", needs_action=True)
    if usage["disk_free_bytes"] - incoming_bytes < 2 * 1024 ** 3:
        raise PermanentError("O disco está quase cheio (menos de 2 GB livres).", needs_action=True)


def validate_video_file(path: Path) -> MediaInfo:
    """Confere se o arquivo e realmente um video utilizavel. Levanta PermanentError com mensagem clara."""
    s = get_settings()
    if not path.exists():
        raise PermanentError("Arquivo não encontrado.")
    # o formato primeiro: um arquivo que nem e de video (ex.: .ini) nao e "vazio ou incompleto"
    if path.suffix.lower() not in ALLOWED_EXT:
        raise PermanentError(f"Formato não suportado ({path.suffix or 'sem extensão'}). Use MP4, MOV, MKV, WEBM, "
                             "AVI, M4V, FLV ou TS.")
    if path.stat().st_size < 1024:
        raise PermanentError("O arquivo enviado está vazio ou incompleto.")
    try:
        info = probe(path)
    except FFmpegError as exc:
        raise PermanentError(f"Não foi possível ler o vídeo: {exc.summary}") from exc
    if not info.has_video or info.width < 160 or info.height < 160:
        raise PermanentError("O arquivo não contém uma faixa de vídeo válida.")
    if info.duration < 5:
        raise PermanentError("O vídeo é curto demais (menos de 5 segundos).")
    if info.duration > s.max_video_hours * 3600:
        raise PermanentError(f"O vídeo passa do limite de {s.max_video_hours:.0f} horas "
                             "(CLIPADOR_MAX_VIDEO_HOURS).")
    return info


def cleanup_temp(max_age_hours: int | None = None) -> int:
    """Remove temporarios antigos (renders interrompidos, uploads parciais). Devolve bytes liberados."""
    s = get_settings()
    cutoff = time.time() - (max_age_hours if max_age_hours is not None else s.temp_max_age_hours) * 3600
    freed = 0
    for item in s.temp_dir.iterdir() if s.temp_dir.exists() else []:
        try:
            if item.stat().st_mtime > cutoff:
                continue
            size = dir_size(item) if item.is_dir() else item.stat().st_size
            if item.is_dir():
                shutil.rmtree(item, ignore_errors=True)
            else:
                item.unlink(missing_ok=True)
            freed += size
        except OSError:
            continue
    return freed


def remove_tree(path: Path) -> bool:
    """Exclui uma pasta somente se ela estiver dentro da pasta de dados do Clipador. Devolve se ela sumiu."""
    s = get_settings()
    try:
        resolved = path.resolve()
        resolved.relative_to(s.data_dir.resolve())
    except (ValueError, OSError):
        return False
    if resolved == s.data_dir.resolve():
        return False
    for attempt in range(5):
        shutil.rmtree(resolved, ignore_errors=True)
        if not resolved.exists():
            return True
        if attempt < 4:
            time.sleep(0.3)  # no Windows, um arquivo ainda aberto (FFmpeg encerrando) impede a exclusao
    return False
