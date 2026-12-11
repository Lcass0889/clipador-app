import json
import subprocess
import threading
import time
from pathlib import Path
from typing import List, Optional, Set, Tuple

import numpy as np

from app.core.config import COOKIES_FILE, PREFETCH_DIR, VIDEO_EXTS, YTDLP_EXE
from app.core.logger import get_logger
from app.core.security import check_disk_space, validate_youtube_url
from app.video_engine.ffmpeg_utils import probe_media

logger = get_logger("downloader")
YT_DOWNLOAD_LOCK = threading.Lock()


def get_ytdlp_auth_args() -> List[str]:
    if COOKIES_FILE.exists() and COOKIES_FILE.stat().st_size > 10:
        return ["--cookies", str(COOKIES_FILE)]
    return []


def parse_multiple_youtube_urls(raw_urls_text: str) -> List[Tuple[str, str, str]]:
    all_items: List[Tuple[str, str, str]] = []
    seen_ids: Set[str] = set()
    auth_args = get_ytdlp_auth_args()
    urls = [u.strip() for u in (raw_urls_text or "").splitlines() if u.strip()]

    for url in urls:
        if not validate_youtube_url(url):
            logger.warning("URL ignorada (inválida ou não-YouTube): %s", url)
            continue
        cmd = [YTDLP_EXE, *auth_args, "--flat-playlist", "--dump-single-json", "--no-warnings", "--ignore-errors", url]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        if not res.stdout.strip():
            logger.warning("yt-dlp não retornou metadados para %s: %s", url, res.stderr[-200:])
            continue
        try:
            data = json.loads(res.stdout)
        except json.JSONDecodeError as exc:
            logger.warning("JSON inválido ao mapear %s: %s", url, exc)
            continue

        def extract_entries(node: object) -> None:
            if not isinstance(node, dict):
                return
            if node.get("entries"):
                for sub in node["entries"]:
                    extract_entries(sub)
            elif node.get("id") and len(str(node["id"])) == 11:
                if node.get("live_status") == "is_live":
                    return
                vid_id = str(node["id"])
                if vid_id not in seen_ids:
                    seen_ids.add(vid_id)
                    all_items.append((f"yt_{vid_id}", f"https://www.youtube.com/watch?v={vid_id}", node.get("title", vid_id)))

        extract_entries(data)
    return all_items


def download_youtube_video(
    url: str,
    vid_id: str,
    target_dir: Path = PREFETCH_DIR,
    wait_before_secs: int = 0,
    cancel_event: Optional[threading.Event] = None,
) -> Tuple[Path, Optional[Path]]:
    if not validate_youtube_url(url):
        raise ValueError(f"URL do YouTube inválida: {url}")

    if wait_before_secs > 0:
        for _ in range(wait_before_secs):
            if cancel_event and cancel_event.is_set():
                raise InterruptedError("Download cancelado durante contagem regressiva.")
            time.sleep(1)

    with YT_DOWNLOAD_LOCK:
        target_dir.mkdir(parents=True, exist_ok=True)
        ok_disk, free_gb = check_disk_space(target_dir, min_free_gb=2.0)
        if not ok_disk:
            raise RuntimeError(f"Espaço insuficiente em disco ({free_gb:.1f} GB livres) para baixar {vid_id}.")

        existing_mp4 = target_dir / f"{vid_id}.mp4"
        if existing_mp4.exists() and probe_media(existing_mp4).valid:
            chat_files = list(target_dir.glob(f"{vid_id}*.json"))
            return existing_mp4, (chat_files[0] if chat_files else None)

        auth_args = get_ytdlp_auth_args()
        client_strategies = [
            [],
            ["--extractor-args", "youtube:player_client=web,ios"],
            ["--extractor-args", "youtube:player_client=android,web"],
        ]
        info = {}
        for strat in client_strategies:
            probe_cmd = [YTDLP_EXE, *auth_args, *strat, "--dump-json", "--no-warnings", url]
            p_res = subprocess.run(probe_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
            if p_res.returncode == 0 and p_res.stdout.strip():
                try:
                    info = json.loads(p_res.stdout)
                    break
                except json.JSONDecodeError as exc:
                    logger.debug("Probe JSON falhou (%s): %s", strat, exc)

        if info.get("is_live"):
            raise RuntimeError("Este vídeo ainda está AO VIVO.")

        fmt = "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best"
        subs = info.get("subtitles") or {}
        has_chat_replay = "live_chat" in subs
        out_tmpl = str(target_dir / f"{vid_id}.%(ext)s")
        last_err = ""

        for strat in client_strategies:
            if cancel_event and cancel_event.is_set():
                raise InterruptedError("Download cancelado pelo usuário.")
            dl_cmd = [
                YTDLP_EXE, *auth_args, *strat,
                "-f", fmt, "--merge-output-format", "mp4",
                "--extractor-retries", "3", "--fragment-retries", "3", "--retries", "3",
                "-o", out_tmpl, url,
            ]
            if has_chat_replay:
                dl_cmd.extend(["--write-subs", "--sub-langs", "live_chat"])
            res = subprocess.run(dl_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800)
            if res.returncode == 0:
                last_err = ""
                break
            err_lines = [l.strip() for l in res.stderr.splitlines() if "ERROR:" in l]
            last_err = err_lines[-1] if err_lines else res.stderr[-300:].strip()
            logger.warning("Estratégia yt-dlp %s falhou: %s", strat, last_err)

        if last_err:
            raise RuntimeError(f"Falha no download yt-dlp: {last_err}")

        mp4_path = target_dir / f"{vid_id}.mp4"
        if not mp4_path.exists():
            cands = [c for c in target_dir.glob(f"{vid_id}.*") if c.suffix.lower() in VIDEO_EXTS]
            if not cands:
                raise RuntimeError(f"Arquivo de vídeo não encontrado após download de {vid_id}.")
            mp4_path = cands[0]

        media_info = probe_media(mp4_path)
        if not media_info.valid:
            mp4_path.unlink(missing_ok=True)
            raise RuntimeError(f"Arquivo baixado está corrompido ou incompleto ({vid_id}): {media_info.error}")

        chat_files = list(target_dir.glob(f"{vid_id}*.json"))
        logger.info("Download validado: %s (%.1fs, %dx%d)", mp4_path.name, media_info.duration, media_info.width, media_info.height)
        return mp4_path, (chat_files[0] if chat_files else None)


def parse_chat_spikes(chat_path: Optional[Path]) -> Set[int]:
    if not chat_path or not chat_path.exists():
        return set()
    msg_per_sec: dict[int, int] = {}
    try:
        for line in chat_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not line.strip():
                continue
            data = json.loads(line)
            offset_ms = int(data.get("replayChatItemAction", {}).get("videoOffsetTimeMsec", 0))
            sec = offset_ms // 1000
            if sec > 0:
                msg_per_sec[sec] = msg_per_sec.get(sec, 0) + 1
        if not msg_per_sec:
            return set()
        avg = float(np.mean(list(msg_per_sec.values())))
        return {s for s, c in msg_per_sec.items() if c > avg * 2.2}
    except Exception as exc:
        logger.warning("Erro ao analisar picos de chat (%s): %s", chat_path.name, exc)
        return set()
