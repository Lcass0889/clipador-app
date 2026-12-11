import os
import re
import shutil
from pathlib import Path
from typing import Tuple

from app.core.config import BASE_DIR, DEFAULT_CORTES_DIR
from app.core.logger import get_logger

logger = get_logger("security")

_RESERVED_WIN_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def sanitize_filename(name: str, max_len: int = 45, default: str = "Video") -> str:
    if not name or not isinstance(name, str):
        return default
    # Remove caracteres proibidos no Windows/Linux e sequencias de traversal
    cleaned = name.replace("..", "")
    cleaned = re.sub(r'[\\/*?:"<>|\x00-\x1f]', "", cleaned).strip()
    cleaned = re.sub(r"\s+", "_", cleaned).strip("._")
    if not cleaned:
        return default
    if cleaned.upper() in _RESERVED_WIN_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned[:max_len]


def validate_output_directory(raw_path: str, fallback: Path = DEFAULT_CORTES_DIR) -> Path:
    if not raw_path or not isinstance(raw_path, str) or not raw_path.strip():
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback

    candidate_str = raw_path.strip()
    # Bloqueia caracteres invalidos de caminho
    if re.search(r'[<>"|?*\x00-\x1f]', candidate_str):
        raise ValueError(f"Caminho de destino contém caracteres inválidos: {candidate_str}")

    candidate = Path(candidate_str).expanduser().resolve()

    # Protege diretorios criticos do sistema
    forbidden_roots = {
        Path("C:/Windows").resolve() if os.name == "nt" else Path("/etc").resolve(),
        Path("C:/Program Files").resolve() if os.name == "nt" else Path("/usr").resolve(),
        Path("/bin").resolve(),
        Path("/sbin").resolve(),
    }
    for froot in forbidden_roots:
        if candidate == froot or froot in candidate.parents:
            raise ValueError(f"Caminho de destino protegido pelo sistema não permitido: {candidate}")

    candidate.mkdir(parents=True, exist_ok=True)
    return candidate


def validate_safe_subpath(base: Path, child_name: str) -> Path:
    base_resolved = base.resolve()
    target = (base_resolved / child_name).resolve()
    if base_resolved != target and base_resolved not in target.parents:
        raise ValueError(f"Tentativa de path traversal bloqueada: {child_name}")
    return target


def check_disk_space(target_path: Path, min_free_gb: float = 2.0) -> Tuple[bool, float]:
    check_dir = target_path if target_path.exists() else BASE_DIR
    usage = shutil.disk_usage(str(check_dir))
    free_gb = usage.free / (1024 ** 3)
    if free_gb < min_free_gb:
        logger.warning("Espaço em disco insuficiente em %s: %.2f GB livres (mínimo %.2f GB)", check_dir, free_gb, min_free_gb)
        return False, free_gb
    return True, free_gb


def validate_youtube_url(url: str) -> bool:
    if not url or not isinstance(url, str):
        return False
    u = url.strip()
    if not (u.startswith("https://") or u.startswith("http://")):
        return False
    return bool(re.match(r"^https?://(www\.|m\.|music\.)?(youtube\.com|youtu\.be)/.+", u, re.IGNORECASE))
