import csv
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Dict, List, Set

from app.core.config import (
    AGENDA_DIR,
    CONTADOR_FILE,
    COOKIES_FILE,
    DEFAULT_CORTES_DIR,
    HISTORICO_FILE,
    HISTORICO_JSON,
    LOGS_DIR,
)
from app.core.logger import get_logger
from app.core.security import sanitize_filename

logger = get_logger("storage")
_STORAGE_LOCK = threading.Lock()


def get_cookies_status_text() -> str:
    if COOKIES_FILE.exists() and COOKIES_FILE.stat().st_size > 10:
        return "✅ Arquivo cookies.txt ativo na pasta."
    return "🟢 Modo Direto Ativo (sem cookies — funciona na maioria dos PCs)."


def handle_cookies_upload(uploaded_file: Any) -> str:
    if uploaded_file is None:
        return get_cookies_status_text()
    src_path = Path(uploaded_file.name if hasattr(uploaded_file, "name") else str(uploaded_file))
    if not src_path.exists():
        return "❌ Arquivo de cookies não encontrado."
    shutil.copyfile(src_path, COOKIES_FILE)
    logger.info("cookies.txt atualizado (%d bytes)", COOKIES_FILE.stat().st_size)
    return get_cookies_status_text()


def clear_cookies_file() -> str:
    if COOKIES_FILE.exists():
        COOKIES_FILE.unlink(missing_ok=True)
        logger.info("cookies.txt removido.")
    return get_cookies_status_text()


def load_historico() -> Set[str]:
    if not HISTORICO_FILE.exists():
        return set()
    return {
        line.strip()
        for line in HISTORICO_FILE.read_text(encoding="utf-8", errors="ignore").splitlines()
        if line.strip()
    }


def append_historico(item_id: str, title: str = "", module: str = "clipper", output_dir: str = "", clips_count: int = 0) -> None:
    with _STORAGE_LOCK:
        with open(HISTORICO_FILE, "a", encoding="utf-8") as f:
            f.write(f"{item_id}\n")

        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        entries: List[Dict[str, Any]] = []
        if HISTORICO_JSON.exists():
            try:
                entries = json.loads(HISTORICO_JSON.read_text(encoding="utf-8"))
                if not isinstance(entries, list):
                    entries = []
            except Exception:
                entries = []

        entries.append({
            "id": item_id,
            "data": datetime.datetime.now().strftime("%d/%m/%Y %H:%M"),
            "modulo": module,
            "titulo": title,
            "qtd_arquivos": clips_count,
            "pasta": output_dir,
        })
        HISTORICO_JSON.write_text(json.dumps(entries[-300:], indent=2, ensure_ascii=False), encoding="utf-8")


def load_historico_table() -> List[List[str]]:
    if not HISTORICO_JSON.exists():
        return [["-", "-", "Nenhum item processado ainda", "0", "-"]]
    try:
        entries = json.loads(HISTORICO_JSON.read_text(encoding="utf-8"))
        rows = [
            [
                e.get("data", "-"),
                e.get("modulo", "-"),
                e.get("titulo", e.get("id", "-")),
                str(e.get("qtd_arquivos", 0)),
                e.get("pasta", "-"),
            ]
            for e in reversed(entries)
        ]
        return rows if rows else [["-", "-", "Nenhum item processado ainda", "0", "-"]]
    except Exception as exc:
        logger.error("Erro ao carregar histórico detalhado: %s", exc)
        return [["-", "-", f"Erro ao ler histórico: {exc}", "0", "-"]]


def clear_historico_action() -> str:
    with _STORAGE_LOCK:
        if HISTORICO_FILE.exists():
            HISTORICO_FILE.unlink(missing_ok=True)
        if HISTORICO_JSON.exists():
            HISTORICO_JSON.unlink(missing_ok=True)
    logger.info("Histórico de processamentos zerado pelo usuário.")
    return "🗑️ Histórico zerado!"


def build_smart_folder_name(prefix: str, raw_title: str) -> tuple[str, str]:
    with _STORAGE_LOCK:
        date_str = datetime.datetime.now().strftime("%d-%m-%Y")
        num = 1
        if CONTADOR_FILE.exists():
            try:
                num = int(CONTADOR_FILE.read_text(encoding="utf-8").strip()) + 1
            except ValueError:
                num = 1
        CONTADOR_FILE.write_text(str(num), encoding="utf-8")
        safe_title = sanitize_filename(raw_title, max_len=38)
        tag = f"{prefix}{num:02d}"
        folder_name = f"{date_str}_{tag}_{safe_title}"
        return tag, folder_name


def file_signature(filepath: Path) -> str:
    st = filepath.stat()
    raw = f"{filepath.name}_{st.st_size}_{int(st.st_mtime)}"
    return "local_" + hashlib.md5(raw.encode("utf-8")).hexdigest()


def open_folder_in_explorer(folder_path: str) -> str:
    target = Path(folder_path.strip()) if folder_path and folder_path.strip() else DEFAULT_CORTES_DIR
    target.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        os.startfile(str(target))
        return f"📂 Pasta aberta: {target}"
    elif shutil.which("xdg-open"):
        subprocess.Popen(["xdg-open", str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return f"📂 Pasta aberta: {target}"
    return f"📂 Caminho da pasta: {target}"


def save_post_kit_and_schedule(
    item_out_dir: Path,
    video_file: Path,
    title: str,
    desc: str,
    tags: str,
    slot_index: int,
    platforms: str = "YouTube Shorts | TikTok | Instagram Reels",
) -> None:
    kit_txt = item_out_dir / f"{video_file.stem}_POSTAR.txt"
    kit_txt.write_text(
        f"TITULO VIRAL:\n{title}\n\n"
        f"LEGENDA / DESCRICAO ({platforms}):\n{desc}\n\n"
        f"HASHTAGS:\n{tags}\n",
        encoding="utf-8",
    )
    AGENDA_DIR.mkdir(parents=True, exist_ok=True)
    csv_path = AGENDA_DIR / "Calendario_Publicacoes.csv"
    with _STORAGE_LOCK:
        file_exists = csv_path.exists()
        base_day = datetime.datetime.now() + datetime.timedelta(days=(slot_index // 3))
        hours = ["12:00", "18:00", "21:00"]
        sched_date = base_day.strftime("%d/%m/%Y")
        sched_time = hours[slot_index % 3]

        with open(csv_path, "a", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f, delimiter=";")
            if not file_exists:
                writer.writerow(["Data_Programada", "Horario", "Plataformas", "Titulo", "Descricao_e_Hashtags", "Arquivo_Video"])
            writer.writerow([sched_date, sched_time, platforms, title, f"{desc} {tags}", str(video_file)])


def load_schedule_table() -> List[List[str]]:
    csv_path = AGENDA_DIR / "Calendario_Publicacoes.csv"
    if not csv_path.exists():
        return [["Nenhum vídeo agendado ainda", "-", "-", "-", "-"]]
    rows = []
    try:
        with open(csv_path, "r", encoding="utf-8-sig") as f:
            reader = csv.reader(f, delimiter=";")
            next(reader, None)
            for r in reader:
                if len(r) >= 5:
                    rows.append(r[:5])
    except Exception as exc:
        logger.error("Erro ao ler calendário CSV: %s", exc)
    return rows if rows else [["Nenhum vídeo agendado ainda", "-", "-", "-", "-"]]
