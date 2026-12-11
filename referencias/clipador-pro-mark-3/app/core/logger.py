import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

from app.core.config import LOGS_DIR, ensure_directories

_LOGGER_NAME = "clipador_mark3"


def get_logger(name: Optional[str] = None) -> logging.Logger:
    ensure_directories()
    root_logger = logging.getLogger(_LOGGER_NAME)
    if not root_logger.handlers:
        root_logger.setLevel(logging.INFO)
        fmt = logging.Formatter(
            "%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        log_file: Path = LOGS_DIR / "clipador_mark3.log"
        file_handler = RotatingFileHandler(
            log_file, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
        )
        file_handler.setFormatter(fmt)
        file_handler.setLevel(logging.DEBUG)
        root_logger.addHandler(file_handler)

        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(fmt)
        stream_handler.setLevel(logging.INFO)
        root_logger.addHandler(stream_handler)

    if name:
        return root_logger.getChild(name)
    return root_logger


def read_recent_logs(max_lines: int = 120) -> str:
    log_file = LOGS_DIR / "clipador_mark3.log"
    if not log_file.exists():
        return "Nenhum log registrado ainda."
    try:
        lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-max_lines:])
    except Exception as exc:
        return f"Erro ao ler logs: {exc}"
